import json, os, shutil, subprocess, sys, threading
import tkinter as tk
from tkinter import messagebox, ttk

# exe로 실행하면 __file__은 임시 폴더를 가리키므로 exe 위치를 기준으로 한다.
HERE = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CFG = os.path.join(HERE, "settings.json")
PRESETS = os.path.join(HERE, "presets.json")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NAMES = {"tap": "클릭", "id": "아이디 입력", "pw": "비밀번호 입력", "swipe": "스와이프", "sleep": "긴 대기",
         "loop": "▼ 반복 시작", "end": "▲ 반복 끝"}


def old_steps(cfg):
    """이전 버전에서 저장한 좌표를 순서 목록으로 옮긴다."""
    p = cfg.get("points", {})
    many = lambda k: cfg.get(k) or ([p[k]] if k in p else [])
    steps = [[k, *p[k]] for k in ("id", "pw") if k in p]
    if "login" in p:
        steps += [["tap", *p["login"]], ["sleep"]]
    steps += [["tap", *q] for q in many("before")]
    if "swipe" in p and "end" in p:
        steps += [["loop"], ["swipe", *p["swipe"], *p["end"]], ["end"]]
    steps += [["tap", *q] for q in many("after") + cfg.get("logout", [])]
    return steps


def expand(steps, count):
    """반복 시작~끝 사이를 count번 펼친다. (목록 번호, 회차, 단계) 목록을 돌려준다."""
    out, start = [], None
    for i, step in enumerate(steps):
        if step[0] == "loop":
            if start is not None:
                raise ValueError("'반복 시작' 안에 또 '반복 시작'이 있습니다.")
            start = i
        elif step[0] == "end":
            if start is None:
                raise ValueError("'반복 끝' 앞에 '반복 시작'이 없습니다.")
            for r in range(1, count + 1):
                out += [(j + 1, r, steps[j]) for j in range(start + 1, i)]
            start = None
        elif start is None:
            out.append((i + 1, 0, step))
    if start is not None:
        raise ValueError("'반복 끝'을 추가하세요.")
    return out


def load_presets():
    if not os.path.exists(PRESETS):
        return {}
    with open(PRESETS, encoding="utf-8") as f:
        return json.load(f)


def write_json(path, data):
    """쓰는 도중에 꺼져도 기존 파일이 깨지지 않게 임시 파일을 거쳐 저장한다."""
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(path + ".tmp", path)


def tool(name):
    local = os.path.join(HERE, name + ".exe")
    return local if os.path.exists(local) else (shutil.which(name) or name)


def adb(*args):
    try:
        r = subprocess.run([tool("adb"), *args], stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=30, creationflags=NOWIN)
    except FileNotFoundError:
        raise RuntimeError(f"adb.exe를 찾을 수 없습니다. 이 폴더에 넣어주세요:\n{HERE}")
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace").strip() or "ADB 명령 실패")
    return r.stdout


def quote(s):
    return "'" + s.replace("'", "'\\''") + "'"


def chunks(text):
    """'input text'는 %s를 공백으로 바꾸므로 % 뒤에서 끊어서 보낸다."""
    parts = text.split("%")
    out = [p + "%" for p in parts[:-1]] + [parts[-1]]
    return [p.replace(" ", "%s") for p in out if p]


def split_line(line, common_pw):
    """'아이디,비번' / '아이디<탭>비번' / '아이디 비번' / '아이디'(공통 비번)"""
    line = line.strip()
    for sep in ("\t", ",", None):
        parts = line.split(sep, 1)
        if len(parts) == 2:
            return parts[0].strip(), parts[1].strip()
    return line, common_pw


class App:
    def __init__(self, root):
        self.root, self.stop = root, threading.Event()
        self.worker = None
        root.title("휴대폰 자동화")
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"520x{sh - 100}+{sw - 530}+0")

        cfg = {}
        if os.path.exists(CFG):
            with open(CFG, encoding="utf-8") as f:
                cfg = json.load(f)
        self.steps = cfg["steps"] if "steps" in cfg else old_steps(cfg)

        pre = tk.Frame(root)
        pre.pack(fill="x", padx=8, pady=(6, 0))
        tk.Label(pre, text="프리셋").pack(side="left")
        self.preset = tk.StringVar(value=cfg.get("preset", ""))
        self.preset_box = ttk.Combobox(pre, textvariable=self.preset, width=12,
                                       postcommand=self.safe(self.list_presets))
        self.preset_box.pack(side="left", padx=4)
        self.new_btn = tk.Button(pre, text="새로 만들기", command=self.safe(self.new_preset))
        self.new_btn.pack(side="left", padx=(0, 4))
        tk.Button(pre, text="저장", command=self.safe(self.save_preset)).pack(side="left")
        self.load_btn = tk.Button(pre, text="불러오기", command=self.safe(self.load_preset))
        self.load_btn.pack(side="left", padx=4)
        tk.Button(pre, text="삭제", command=self.safe(self.delete_preset)).pack(side="left")

        top = tk.Frame(root)
        top.pack(fill="x", padx=8, pady=4)
        self.vars, self.defaults = {}, {}
        fields = [("pkg", "앱 패키지명", ""), ("common", "공통 비밀번호", ""),
                  ("count", "반복 횟수", "20"), ("gap", "스와이프 후 대기(초)", "1.0"),
                  ("wait", "클릭 후 대기(초)", "1.5"), ("load", "긴 대기(초)", "5"),
                  ("line", "다음에 쓸 줄", "1"), ("typing", "입력 간격(초)", "0.05"),
                  ("size", "한 번에 입력할 글자 수", "1")]
        for i, (key, label, default) in enumerate(fields):
            tk.Label(top, text=label).grid(row=i, column=0, sticky="w")
            self.defaults[key] = default
            self.vars[key] = tk.StringVar(value=cfg.get(key, default))
            tk.Entry(top, textvariable=self.vars[key], width=30,
                     show="*" if key == "common" else "").grid(row=i, column=1, sticky="w")
        tk.Button(top, text="현재 앱 가져오기", command=self.safe(self.current_app)).grid(row=0, column=2)
        self.relaunch = tk.BooleanVar(value=cfg.get("relaunch", False))
        tk.Checkbutton(top, text="매 사이클마다 앱 실행", variable=self.relaunch).grid(row=len(fields), column=1, sticky="w")

        add = tk.Frame(root)
        add.pack(fill="x", padx=8, pady=2)
        for kind, label in (("tap", "클릭 추가"), ("id", "아이디 칸"), ("pw", "비번 칸"),
                            ("swipe", "스와이프"), ("sleep", "긴 대기")):
            tk.Button(add, text=label, command=self.safe(lambda k=kind: self.add(k))).pack(side="left", expand=True, fill="x")

        loop = tk.Frame(root)
        loop.pack(fill="x", padx=8)
        for kind, label in (("loop", "반복 시작"), ("end", "반복 끝")):
            tk.Button(loop, text=label, command=self.safe(lambda k=kind: self.add(k))).pack(side="left", expand=True, fill="x")

        self.live = tk.BooleanVar(value=cfg.get("live", True))
        tk.Checkbutton(root, text="좌표를 찍으면 폰에서도 바로 실행", variable=self.live).pack(anchor="w", padx=8)

        self.box = tk.Listbox(root, height=10, exportselection=False, selectmode="extended")
        self.box.pack(fill="x", padx=8)
        edit = tk.Frame(root)
        edit.pack(fill="x", padx=8, pady=2)
        tk.Button(edit, text="▲ 위로", command=self.safe(lambda: self.move(-1))).pack(side="left")
        tk.Button(edit, text="▼ 아래로", command=self.safe(lambda: self.move(1))).pack(side="left", padx=4)
        tk.Button(edit, text="선택 삭제", command=self.safe(self.delete)).pack(side="left")
        tk.Button(edit, text="선택 해제",
                  command=lambda: self.box.selection_clear(0, "end")).pack(side="left", padx=(4, 0))
        tk.Button(edit, text="전부 지우기", command=self.safe(self.clear)).pack(side="left", padx=4)
        self.refresh()

        bar = tk.Frame(root)
        bar.pack(fill="x", padx=8, pady=4)
        tk.Button(bar, text="화면 띄우기", command=self.safe(self.mirror)).pack(side="left")
        self.start_btn = tk.Button(bar, text="시작", width=10, command=self.safe(self.start))
        self.start_btn.pack(side="left", padx=4)
        self.test_btn = tk.Button(bar, text="선택부터 테스트", command=self.safe(self.test))
        self.test_btn.pack(side="left", padx=(0, 4))
        tk.Button(bar, text="정지", width=10, command=self.stop.set).pack(side="left")
        self.status = tk.Label(root, text="대기 중", anchor="w")
        self.status.pack(fill="x", padx=8)

        tk.Label(root, text="메모장: '아이디,비밀번호' (더블클릭한 줄부터 시작)").pack()
        self.memo = tk.Text(root, wrap="none", font=("Consolas", 11), undo=True)
        self.memo.pack(fill="both", expand=True, padx=8, pady=4)
        self.memo.insert("1.0", cfg.get("memo", ""))
        self.memo.tag_config("cur", background="#3874d8", foreground="white")
        self.memo.bind("<Double-Button-1>", self.pick_line)
        self.highlight(self.vars["line"].get())
        root.protocol("WM_DELETE_WINDOW", self.close)

    def safe(self, fn):
        def run():
            try:
                fn()
            except Exception as e:
                messagebox.showerror("오류", str(e))
        return run

    def save(self):
        data = {k: v.get() for k, v in self.vars.items()}
        data.update(steps=self.steps, live=self.live.get(), relaunch=self.relaunch.get(), memo=self.memo.get("1.0", "end-1c"),
                    preset=self.preset.get())
        write_json(CFG, data)

    def list_presets(self):
        self.preset_box["values"] = sorted(load_presets())

    def preset_name(self):
        name = self.preset.get().strip()
        if not name:
            raise ValueError("프리셋 이름을 입력하거나 목록에서 고르세요.")
        return name

    def new_preset(self):
        """순서 목록과 설정값을 처음 상태로 되돌린다. 메모장과 '다음에 쓸 줄'은 그대로 둔다."""
        if self.worker and self.worker.is_alive():
            return
        if not messagebox.askyesno("확인", "순서와 설정을 비우고 새로 만들까요?\n저장하지 않은 내용은 사라집니다."):
            return
        for key, var in self.vars.items():
            if key != "line":
                var.set(self.defaults[key])
        self.live.set(True)
        self.relaunch.set(False)
        self.steps = []
        self.preset.set("")
        self.changed()
        self.status.config(text="새 프리셋: 설정 후 이름을 입력하고 저장하세요")

    def save_preset(self):
        """순서 목록과 설정값을 저장한다. 메모장과 '다음에 쓸 줄'은 넣지 않는다."""
        name, presets = self.preset_name(), load_presets()
        if name in presets and not messagebox.askyesno("확인", f"'{name}' 프리셋을 덮어쓸까요?"):
            return
        data = {k: v.get() for k, v in self.vars.items() if k != "line"}
        data.update(steps=self.steps, live=self.live.get(), relaunch=self.relaunch.get())
        presets[name] = data
        write_json(PRESETS, presets)
        self.preset.set(name)
        self.save()
        self.status.config(text=f"'{name}' 프리셋을 저장했습니다")

    def load_preset(self):
        if self.worker and self.worker.is_alive():
            return
        name, presets = self.preset_name(), load_presets()
        if name not in presets:
            raise ValueError(f"'{name}' 프리셋이 없습니다.")
        data = presets[name]
        for key, var in self.vars.items():
            if key != "line" and key in data:
                var.set(data[key])
        self.live.set(data.get("live", True))
        self.relaunch.set(data.get("relaunch", False))
        self.steps = [list(step) for step in data.get("steps", [])]
        self.preset.set(name)
        self.changed()
        self.status.config(text=f"'{name}' 프리셋을 불러왔습니다")

    def delete_preset(self):
        name, presets = self.preset_name(), load_presets()
        if name not in presets:
            raise ValueError(f"'{name}' 프리셋이 없습니다.")
        if not messagebox.askyesno("확인", f"'{name}' 프리셋을 삭제할까요?"):
            return
        del presets[name]
        write_json(PRESETS, presets)
        self.preset.set("")
        self.save()
        self.status.config(text=f"'{name}' 프리셋을 삭제했습니다")

    def close(self):
        self.stop.set()
        self.save()
        self.root.destroy()

    def refresh(self):
        self.box.delete(0, "end")
        for i, step in enumerate(self.steps, 1):
            self.box.insert("end", f"{i}. {NAMES[step[0]]} {tuple(step[1:]) if step[1:] else ''}")

    def changed(self):
        self.refresh()
        self.save()

    def insert(self, step):
        """선택한 단계가 있으면 그 위에, 없으면 맨 끝에 넣는다. 선택은 유지한다."""
        picked = self.box.curselection()
        at = picked[0] if picked else len(self.steps)
        self.steps.insert(at, step)
        self.changed()
        if picked:
            self.box.selection_set(at + 1)
            self.box.see(at + 1)
        else:
            self.box.see("end")

    def record(self, step):
        """목록에 넣고, 켜져 있으면 폰에서도 한 번 실행해 다음 화면으로 넘긴다."""
        self.insert(step)
        if self.live.get():
            kind, *at = step
            if kind == "swipe":
                self.swipe(at)
            else:
                adb("shell", "input", "swipe", *map(str, at), *map(str, at), "100")

    def delete(self):
        for i in reversed(self.box.curselection() or (len(self.steps) - 1,)):
            if 0 <= i < len(self.steps):
                del self.steps[i]
        self.changed()

    def move(self, d):
        """선택한 단계들을 한 칸 위(-1)나 아래(1)로 옮긴다. 선택은 따라간다."""
        picked = list(self.box.curselection())
        if not picked or picked[0] + d < 0 or picked[-1] + d >= len(self.steps):
            return
        top = self.box.yview()[0]
        for i in picked if d < 0 else reversed(picked):
            self.steps[i], self.steps[i + d] = self.steps[i + d], self.steps[i]
        self.changed()
        self.box.yview_moveto(top)
        for i in picked:
            self.box.selection_set(i + d)
        self.box.see(picked[0 if d < 0 else -1] + d)

    def clear(self):
        if messagebox.askyesno("확인", "순서를 전부 지울까요?"):
            self.steps = []
            self.changed()

    def add(self, kind):
        if kind in ("sleep", "loop", "end"):
            self.insert([kind])
        elif kind == "swipe":
            self.pick("마우스로 끌어서 스와이프하세요",
                      lambda g: self.record(["swipe", *g]), drag=True)
        else:
            self.pick("누를 지점을 클릭하세요",
                      lambda p: self.record([kind, *p]))

    def screenshot(self):
        img = tk.PhotoImage(data=adb("exec-out", "screencap", "-p"))
        return img

    def pick(self, title, then, drag=False):
        img = self.screenshot()
        k = max(1, -(-img.height() // (self.root.winfo_screenheight() - 120)))
        small = img.subsample(k)
        win = tk.Toplevel(self.root)
        win.title(title)
        win.geometry("+0+0")
        label = tk.Canvas(win, width=small.width(), height=small.height(),
                          bd=0, highlightthickness=0, cursor="crosshair")
        label.create_image(0, 0, image=small, anchor="nw")
        label.image = small
        label.pack()

        def clicked(e):
            win.destroy()
            self.safe(lambda: then([e.x * k, e.y * k]))()

        began = []

        def pressed(e):
            began[:] = [e.x, e.y, e.time]

        def moved(e):
            if began:  # 끄는 동안 선을 보여준다
                label.delete("line")
                label.create_line(*began[:2], e.x, e.y, fill="red", width=3, arrow="last", tags="line")

        def released(e):
            if not began:
                return
            x, y, t = began
            began.clear()
            if abs(e.x - x) + abs(e.y - y) < 10:  # 그냥 클릭한 건 무시
                label.delete("line")
                return
            ms = min(max(e.time - t, 100), 3000)
            win.destroy()
            self.safe(lambda: then([x * k, y * k, e.x * k, e.y * k, ms]))()

        if drag:
            label.bind("<ButtonPress-1>", pressed)
            label.bind("<B1-Motion>", moved)
            label.bind("<ButtonRelease-1>", released)
        else:
            label.bind("<Button-1>", clicked)

    def current_app(self):
        out = adb("shell", "dumpsys", "window").decode(errors="replace")
        for line in out.splitlines():
            if "mCurrentFocus" in line and "/" in line:
                self.vars["pkg"].set(line.split("/")[0].split()[-1])
                return
        raise RuntimeError("휴대폰에서 대상 앱을 연 상태로 다시 눌러주세요.")

    def mirror(self):
        try:
            subprocess.Popen([tool("scrcpy"), "--window-x=0", "--window-y=40"], creationflags=NOWIN)
        except FileNotFoundError:
            raise RuntimeError(f"scrcpy.exe를 찾을 수 없습니다. 이 폴더에 넣어주세요:\n{HERE}")

    def highlight(self, n):
        self.memo.tag_remove("cur", "1.0", "end")
        self.memo.tag_add("cur", f"{n}.0", f"{n}.0 lineend+1c")
        self.memo.see(f"{n}.0")

    def pick_line(self, event):
        """더블클릭한 아이디 줄을 시작 줄로 정한다."""
        if self.worker and self.worker.is_alive():
            return "break"
        n = int(self.memo.index(f"@{event.x},{event.y}").split(".")[0])
        if self.memo.get(f"{n}.0", f"{n}.0 lineend").strip():
            self.vars["line"].set(str(n))
            self.highlight(n)
            self.status.config(text=f"{n}번째 줄부터 시작합니다")
            self.save()
        return "break"

    def test(self):
        """선택한 단계부터 목록 끝까지, 지금 줄의 아이디로 한 번만 실행한다."""
        picked = self.box.curselection()
        if not picked:
            raise ValueError("시작할 단계를 목록에서 선택하세요.")
        self.start(testing=True)

    def start(self, testing=False):
        """1개 선택: 첫 아이디만 거기서부터. 여러 개 선택: 선택한 것만 정지할 때까지 반복."""
        if self.worker and self.worker.is_alive():
            return
        picked = self.box.curselection()
        first_step = picked[0] + 1 if picked else 1
        v = {key: var.get() for key, var in self.vars.items()}
        count, first = int(v["count"]), int(v["line"])
        gap, wait, load = float(v["gap"]), float(v["wait"]), float(v["load"])
        if count < 0 or first < 1 or min(gap, wait, load) < 0:
            raise ValueError("숫자 설정을 확인하세요.")
        if not self.steps:
            raise ValueError("클릭 순서를 먼저 추가하세요.")
        typing, size = float(v["typing"]), int(v["size"])
        if typing < 0 or size < 1:
            raise ValueError("입력 간격은 0 이상, 글자 수는 1 이상이어야 합니다.")
        repeat = not testing and len(picked) > 1
        if repeat:  # 반복 시작/끝 표시는 동작이 아니므로 뺀다
            chosen = [(i + 1, self.steps[i]) for i in picked if self.steps[i][0] not in ("loop", "end")]
            if not chosen:
                raise ValueError("반복할 동작을 선택하세요.")
            user = pw = ""
            if any(step[0] in ("id", "pw") for _, step in chosen):
                lines = self.memo.get("1.0", "end-1c").split("\n")
                line = lines[first - 1] if first <= len(lines) else ""
                user, pw = split_line(line, v["common"]) if line.strip() else ("", "")
                if not user or not pw or not all(t.isascii() and t.isprintable() for t in (user, pw)):
                    raise ValueError(f"{first}번째 줄의 아이디/비밀번호를 확인하세요.")
            self.launch_worker(self.run_repeat, (chosen, user, pw, gap, wait, load, typing, size))
            return
        plan = expand(self.steps, count)  # 반복 짝 확인
        if not any(i >= first_step for i, _, _ in plan):
            raise ValueError("선택한 단계 뒤에 실행할 동작이 없습니다.")
        lines = self.memo.get("1.0", "end-1c").split("\n")
        jobs = []
        for n, line in enumerate(lines[first - 1:], first):
            if not line.strip():
                continue
            user, pw = split_line(line, v["common"])
            if not user or not pw:
                raise ValueError(f"{n}번째 줄의 아이디/비밀번호를 확인하세요.")
            if not all(t.isascii() and t.isprintable() for t in (user, pw)):
                raise ValueError(f"{n}번째 줄에 영문 외 문자가 있습니다.")
            jobs.append((n, user, pw))
        if not jobs:
            raise ValueError("처리할 줄이 없습니다.")
        if testing:
            jobs = jobs[:1]
        args = (jobs, count, gap, wait, load, v["pkg"].strip(), self.relaunch.get(),
                list(self.steps), first_step, typing, size, testing)
        self.launch_worker(self.run, args)
        if not testing:  # 선택이 남아 있으면 다음 시작 때도 중간부터 가므로 풀어둔다
            self.box.selection_clear(0, "end")

    def launch_worker(self, target, args):
        adb("get-state")  # 연결 확인
        self.save()
        self.stop.clear()
        self.memo.config(state="disabled")
        self.start_btn.config(state="disabled")
        self.test_btn.config(state="disabled")
        self.load_btn.config(state="disabled")
        self.new_btn.config(state="disabled")
        self.worker = threading.Thread(target=target, args=args, daemon=True)
        self.worker.start()

    def do(self, kind, at, user, pw, gap, wait, load, typing, size):
        if kind == "tap":
            self.tap(at, wait)
        elif kind in ("id", "pw"):
            self.type_into(at, user if kind == "id" else pw, wait, typing, size)
        elif kind == "sleep":
            self.pause(load)
        else:
            self.pause(0)
            self.swipe(at)
            self.pause(gap)

    def run_repeat(self, chosen, user, pw, gap, wait, load, typing, size):
        """선택한 단계만 정지를 누를 때까지 반복한다. 다음 줄로 넘기지 않는다."""
        result, r = "정지됨", 0
        try:
            while True:
                r += 1
                for i, (kind, *at) in chosen:
                    self.pause(0)
                    text = f"선택 반복 {r}회차 - {i}번 {NAMES[kind]}"
                    self.ui(lambda text=text: self.status.config(text=text))
                    self.do(kind, at, user, pw, gap, wait, load, typing, size)
        except InterruptedError:
            pass
        except Exception as e:
            result = f"오류: {e}"
        self.ui(lambda: self.finish(result))

    def ui(self, fn):
        self.root.after(0, fn)

    def mark(self, n, message):
        self.highlight(n)
        self.status.config(text=message)

    def pause(self, sec):
        if self.stop.wait(sec):
            raise InterruptedError

    def swipe(self, at):
        """[x1, y1, x2, y2, 걸리는 시간(ms)]. 예전에 저장한 좌표 4개짜리는 300ms."""
        x1, y1, x2, y2, ms = [*at, 300][:5]
        adb("shell", "input", "swipe", *map(str, (x1, y1, x2, y2, ms)))

    def tap(self, p, wait):
        self.pause(0)
        adb("shell", "input", "swipe", *map(str, p), *map(str, p), "100")
        self.pause(wait)

    def launch(self, pkg, wait):
        if pkg:
            adb("shell", "monkey", "-p", quote(pkg), "-c", "android.intent.category.LAUNCHER", "1")
            self.pause(wait + 2)

    def type_into(self, p, text, wait, typing, size):
        self.tap(p, wait)
        adb("shell", "input", "keyevent", "123")  # 커서를 끝으로
        adb("shell", "input", "keyevent", *["67"] * 60)  # 남아 있는 글자 지우기
        self.pause(0.5)  # 지우기가 끝난 뒤에 입력
        for k in range(0, len(text), size):  # 여러 글자를 한 번에 보내면 빠질 수 있다
            for part in chunks(text[k:k + size]):
                adb("shell", "input", "text", quote(part))
            self.pause(typing)
        self.pause(wait)

    def done(self, n):
        self.vars["line"].set(str(n + 1))
        self.save()

    def run(self, jobs, count, gap, wait, load, pkg, relaunch, steps, first_step, typing, size, testing):
        result = "테스트 완료" if testing else "모든 줄 완료"
        try:
            resume = first_step > 1  # 중간부터 할 때는 지금 화면을 그대로 쓴다
            if not relaunch and not testing and not resume:
                self.launch(pkg, wait)
            for n, user, pw in jobs:
                self.ui(lambda n=n: self.mark(n, f"{n}번째 줄 진행 중"))
                if relaunch and not testing and not resume:
                    self.launch(pkg, wait)
                plan = expand(steps, count)
                if testing or resume:
                    plan = plan[next(k for k, p in enumerate(plan) if p[0] >= first_step):]
                    resume = False  # 다음 아이디부터는 처음부터
                for i, r, (kind, *at) in plan:
                    text = f"{n}번째 줄 - {i}번 {NAMES[kind]}" + (f" (반복 {r}/{count})" if r else "")
                    self.ui(lambda text=text: self.status.config(text=text))
                    self.do(kind, at, user, pw, gap, wait, load, typing, size)
                if not testing:  # 테스트는 다음 줄로 넘기지 않는다
                    self.ui(lambda n=n: self.done(n))  # 순서가 모두 끝나야 다음 줄
        except InterruptedError:
            result = "정지됨"
        except Exception as e:
            result = f"오류: {e}"
        self.ui(lambda: self.finish(result))

    def finish(self, message):
        self.memo.config(state="normal")
        self.start_btn.config(state="normal")
        self.test_btn.config(state="normal")
        self.load_btn.config(state="normal")
        self.new_btn.config(state="normal")
        self.status.config(text=message)
        self.save()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
