import json, os, shutil, subprocess, sys, threading, time
import tkinter as tk
from tkinter import messagebox, ttk

# exe로 실행하면 __file__은 임시 폴더를 가리키므로 exe 위치를 기준으로 한다.
HERE = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CFG = os.path.join(HERE, "settings.json")
PRESETS = os.path.join(HERE, "presets.json")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BG, FONT = "#e2e8f0", "맑은 고딕"
NAVY, CARD, BORDER = "#0f172a", "white", "#94a3b8"
ACCENT, EMERALD, DANGER, WARNING = "#1d4ed8", "#047857", "#b91c1c", "#b45309"
TEXT, SUB = "#0f172a", "#475569"
KIND_COLORS = {"tap": "#1d4ed8", "id": "#7e22ce", "pw": "#7e22ce", "swipe": "#047857",
               "sleep": "#475569", "check": "#b45309", "loop": "#b91c1c", "end": "#b91c1c"}
NAMES = {"tap": "클릭", "id": "아이디 입력", "pw": "비밀번호 입력", "swipe": "스와이프", "sleep": "긴 대기", "check": "화면 확인",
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


def precise_swipe(x1, y1, x2, y2):
    """관성(플링) 없이 딱 그 거리만 스크롤한다.

    input swipe는 일정 속도로 움직이다가 그대로 놓아서, 놓는 순간의
    속도로 화면이 더 굴러간다(매번 멈추는 위치가 달라지는 원인).
    여기서는 끝으로 갈수록 천천히 움직이는 감속 곡선으로 점을 찍어
    놓는 순간 속도를 거의 0으로 만든다. 스크롤 거리 = 드래그 거리.
    """
    steps = 16
    cmds = [f"input motionevent DOWN {x1} {y1}"]
    for i in range(1, steps + 1):
        t = i / steps
        eased = 1 - (1 - t) ** 3  # ease-out: 끝에서 감속
        x = round(x1 + (x2 - x1) * eased)
        y = round(y1 + (y2 - y1) * eased)
        cmds.append(f"input motionevent MOVE {x} {y}")
    cmds.append(f"input motionevent MOVE {x2} {y2}")
    cmds.append(f"input motionevent UP {x2} {y2}")
    try:
        adb("shell", "; ".join(cmds))
    except RuntimeError:
        # motionevent를 모르는 구형 기기: 느린 스와이프로 관성 최소화
        dist = ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5
        adb("shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2),
            str(int(min(2000, max(800, dist * 1.2)))))


class ScreenTimeout(Exception):
    """화면 확인 단계에서 기다리던 화면이 나오지 않았다."""


OFFSETS = range(-16, 17, 8)  # 지점 주변 5x5곳의 색을 비교한다


def matches(raw, x, y, colors):
    """screencap 원본(헤더 + RGBA)의 지점 주변 색이 저장한 색과 비슷한지 본다."""
    w, h = int.from_bytes(raw[:4], "little"), int.from_bytes(raw[4:8], "little")
    head = len(raw) - w * h * 4
    if head not in (12, 16):
        raise RuntimeError("화면 캡처 형식을 읽을 수 없습니다.")
    good = 0
    points = [(x + dx, y + dy) for dy in OFFSETS for dx in OFFSETS]
    for (px, py), color in zip(points, colors):
        if 0 <= px < w and 0 <= py < h:
            i = head + (py * w + px) * 4
            good += all(abs(a - b) <= 24 for a, b in zip(raw[i:i + 3], color))
    return good >= len(points) * 0.85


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
        root.title("휴대폰 자동화 v8")
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"660x{sh - 100}+{max(sw - 670, 0)}+0")
        root.minsize(620, 640)

        cfg = {}
        if os.path.exists(CFG):
            with open(CFG, encoding="utf-8") as f:
                cfg = json.load(f)
        self.steps = cfg["steps"] if "steps" in cfg else old_steps(cfg)

        self.vars, self.defaults = {}, {}
        for key, default in (("pkg", ""), ("common", ""), ("count", "20"), ("gap", "1.0"), ("wait", "1.5"),
                             ("load", "5"), ("limit", "15"), ("typing", "0.05"), ("size", "1"), ("speed", "1"), ("swipe_ms", "500")):
            self.defaults[key] = default
            self.vars[key] = tk.StringVar(value=cfg.get(key, default))
        self.relaunch = tk.BooleanVar(value=cfg.get("relaunch", False))
        self.live = tk.BooleanVar(value=cfg.get("live", True))
        self.auto_off = tk.BooleanVar(value=cfg.get("auto_off", True))
        self.show_marks = tk.BooleanVar(value=cfg.get("show_marks", True))
        self.show_labels = tk.BooleanVar(value=cfg.get("show_labels", True))
        self.precise = tk.BooleanVar(value=cfg.get("precise", True))

        style = ttk.Style(root)
        style.theme_use("clam")
        root.configure(bg=BG)
        root.option_add("*Font", (FONT, 10))
        style.configure(".", background=BG, font=(FONT, 10))
        style.configure("TNotebook", borderwidth=0, background=BG)
        style.configure("TNotebook.Tab", padding=(22, 9), background="#cbd5e1", foreground=TEXT,
                        font=(FONT, 11, "bold"))
        style.map("TNotebook.Tab", background=[("selected", NAVY)], foreground=[("selected", "white")])
        style.configure("Treeview", font=(FONT, 11), rowheight=30, background="white",
                        fieldbackground="white", foreground=TEXT)
        style.configure("Treeview.Heading", font=(FONT, 10, "bold"), background=NAVY, foreground="white")
        style.map("Treeview", background=[("selected", ACCENT)], foreground=[("selected", "white")])

        self.build_header(root, cfg)
        tabs = ttk.Notebook(root)
        tabs.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        pages = []
        for title in ("아이디 목록", "순서 만들기", "설정"):
            page = tk.Frame(tabs, bg=BG, padx=8, pady=8)
            tabs.add(page, text=title)
            pages.append(page)
        self.build_memo(pages[0], cfg)
        self.build_steps(pages[1])
        self.build_settings(pages[2])
        root.bind_all("<F5>", lambda e: self.safe(self.start)())
        root.bind_all("<Escape>", lambda e: self.stop.set())
        root.protocol("WM_DELETE_WINDOW", self.close)

    def button(self, parent, text, command, color="white", fg="#222", **kw):
        return tk.Button(parent, text=text, command=command, bg=color, fg=fg, relief="flat", bd=0,
                         activebackground=color, activeforeground=fg, disabledforeground="#aaa",
                         highlightthickness=1, highlightbackground=BORDER, cursor="hand2",
                         **{"padx": 10, "pady": 4, **kw})

    def build_header(self, root, cfg):
        """프리셋, 실행 버튼, 배속, 상태. 어느 탭에서든 보인다."""
        head = tk.Frame(root, bg=NAVY, padx=12, pady=10)
        head.pack(fill="x")
        tk.Label(head, text="휴대폰 자동화", bg=NAVY, fg="white",
                 font=(FONT, 16, "bold")).pack(side="left")
        tk.Label(head, text="반복 작업 매크로", bg=NAVY, fg="#cbd5e1",
                 font=(FONT, 10)).pack(side="left", padx=(8, 0), pady=(6, 0))
        self.device_label = tk.Label(head, text="기기 미확인", bg=EMERALD, fg="white",
                                     font=(FONT, 9, "bold"), padx=8, pady=3)
        self.device_label.pack(side="right")

        pre = tk.Frame(root, bg=CARD, padx=10, pady=8,
                       highlightthickness=1, highlightbackground=BORDER)
        pre.pack(fill="x", padx=10, pady=(10, 6))
        tk.Label(pre, text="프리셋", bg=CARD, font=(FONT, 10, "bold")).pack(side="left")
        self.preset = tk.StringVar(value=cfg.get("preset", ""))
        self.preset_box = ttk.Combobox(pre, textvariable=self.preset, width=16,
                                       postcommand=self.safe(self.list_presets))
        self.preset_box.pack(side="left", padx=6)
        self.load_btn = self.button(pre, "불러오기", self.safe(self.load_preset))
        self.load_btn.pack(side="left")
        self.button(pre, "저장", self.safe(self.save_preset)).pack(side="left", padx=4)
        self.new_btn = self.button(pre, "새로", self.safe(self.new_preset))
        self.new_btn.pack(side="left")
        self.button(pre, "삭제", self.safe(self.delete_preset), fg=DANGER).pack(side="left", padx=4)

        bar = tk.Frame(root, bg=BG)
        bar.pack(fill="x", padx=10)
        big = {"width": 10, "pady": 11, "font": (FONT, 14, "bold")}
        self.start_btn = self.button(bar, "▶ 시작  F5", self.safe(self.start), EMERALD, "white", **big)
        self.start_btn.pack(side="left")
        self.button(bar, "■ 정지  Esc", self.stop.set, DANGER, "white", **big).pack(side="left", padx=(6, 0))
        self.test_btn = self.button(bar, "선택부터\n테스트", self.safe(self.test), pady=7)
        self.test_btn.pack(side="left", padx=8, fill="y")
        self.button(bar, "기기\n확인", self.safe(self.check_device), pady=7).pack(side="left", fill="y")
        self.button(bar, "화면\n띄우기", self.safe(self.mirror), pady=7).pack(side="right", fill="y")

        speed_bar = tk.Frame(root, bg=CARD, padx=10, pady=7,
                             highlightthickness=1, highlightbackground=BORDER)
        speed_bar.pack(fill="x", padx=10, pady=(8, 0))
        tk.Label(speed_bar, text="배속", bg=CARD, font=(FONT, 11, "bold")).pack(side="left")
        tk.Checkbutton(speed_bar, text="정밀 스와이프 (관성 없이 딱 그 거리만)",
                       variable=self.precise, bg=CARD, font=(FONT, 9),
                       command=self.save).pack(side="right")
        self.speed_buttons = {}
        for value in ("1", "2", "3", "4"):
            btn = self.button(speed_bar, f"x{value}",
                              self.safe(lambda v=value: self.set_speed(v)),
                              width=5, pady=5, font=(FONT, 11, "bold"))
            btn.pack(side="left", padx=(6, 0))
            self.speed_buttons[value] = btn
        self.refresh_speed_buttons()

        self.status = tk.Label(root, text="대기 중", anchor="w", bg=NAVY, fg="white",
                               font=(FONT, 11, "bold"), padx=12, pady=8)
        self.status.pack(fill="x", padx=10, pady=8)

    def set_speed(self, value):
        self.vars["speed"].set(value)
        self.refresh_speed_buttons()
        self.save()
        speed = float(value)
        try:
            swipe_ms = int(float(self.vars["swipe_ms"].get()))
        except ValueError:
            swipe_ms = 500
        self.status.config(
            text=f"배속 x{value} 적용: 클릭 {max(10, int(100 / speed))}ms · "
                 f"스와이프 {swipe_ms}→{max(50, int(swipe_ms / speed))}ms · 모든 대기 {value}분의 1")

    def refresh_speed_buttons(self):
        current = self.vars["speed"].get() if "speed" in self.vars else "1"
        for value, btn in getattr(self, "speed_buttons", {}).items():
            if value == current:
                btn.config(bg=ACCENT, fg="white", activebackground=ACCENT, activeforeground="white")
            else:
                btn.config(bg="white", fg=TEXT, activebackground="white", activeforeground=TEXT)

    def _parse_speed(self):
        """지금 화면에서 고른 배속. 실행을 시작할 때마다 새로 읽는다."""
        try:
            return max(1.0, min(4.0, float(self.vars["speed"].get())))
        except (ValueError, KeyError):
            return 1.0

    def speed_factor(self):
        # 실행 중에는 시작할 때 고정한 배속을 쓰고, 끝나면 _speed를 비워
        # 다음 실행에서 새로 고른 배속이 적용되게 한다.
        if getattr(self, "_speed", None):
            return self._speed
        return self._parse_speed()

    def check_device(self):
        state = adb("get-state").decode(errors="replace").strip()
        size = adb("shell", "wm", "size").decode(errors="replace").strip().splitlines()
        model = adb("shell", "getprop", "ro.product.model").decode(errors="replace").strip()
        text = f"{model or '기기'} · {size[-1].replace('Physical size: ', '') if size else ''}"
        self.device_label.config(text=text, bg=EMERALD if state == "device" else DANGER)
        self.status.config(text=f"기기 연결 확인: {text} ({state})")

    def build_memo(self, page, cfg):
        head = tk.Frame(page, bg=BG)
        head.pack(fill="x")
        self.button(head, "모두 체크", self.safe(lambda: self.check_all(True))).pack(side="left")
        self.button(head, "모두 해제", self.safe(lambda: self.check_all(False))).pack(side="left", padx=4)
        self.button(head, "실패만 체크", self.safe(self.check_failed)).pack(side="left")
        self.count_label = tk.Label(head, bg=BG, font=(FONT, 10, "bold"))
        self.count_label.pack(side="right")
        tk.Label(page, text="한 줄에 '아이디,비밀번호'  ·  체크한 줄만 실행  ·  빨간 줄은 실패",
                 bg=BG, fg=SUB, anchor="w", font=(FONT, 10)).pack(fill="x", pady=(6, 2))
        tk.Checkbutton(page, text="완료한 줄은 체크 해제", variable=self.auto_off, bg=BG,
                       activebackground=BG).pack(side="bottom", anchor="w")

        body = tk.Frame(page, bg="white", highlightthickness=1, highlightbackground=BORDER)
        body.pack(fill="both", expand=True)
        self.gutter = tk.Canvas(body, width=28, bg="#f7f8fa", highlightthickness=0, cursor="hand2")
        self.gutter.pack(side="left", fill="y")
        scroll = ttk.Scrollbar(body)
        scroll.pack(side="right", fill="y")
        self.memo = tk.Text(body, wrap="none", font=("Consolas", 12), undo=True, width=1, height=1,
                            bd=0, spacing1=2, spacing3=2)
        self.memo.pack(side="left", fill="both", expand=True)
        scroll.config(command=self.memo.yview)
        self.memo.insert("1.0", cfg.get("memo", ""))
        self.memo.edit_reset()  # Ctrl+Z로 메모 전체가 지워지지 않게
        self.memo.edit_modified(False)
        self.memo.tag_config("off", foreground="#94a3b8")
        self.memo.tag_config("fail", background="#fecaca", foreground="#991b1b")
        self.memo.tag_config("cur", background=ACCENT, foreground="white")
        # 이전 버전의 '다음에 쓸 줄' 앞은 이미 쓴 줄이므로 해제 상태로 옮긴다
        for n in cfg["off"] if "off" in cfg else range(1, int(cfg.get("line", 1))):
            self.set_checked(n, False)
        for n in cfg.get("fail", []):
            self.set_failed(n, True)

        def scrolled(*args):
            scroll.set(*args)
            self.redraw_later()

        def modified(e):
            if self.memo.edit_modified():
                self.memo.edit_modified(False)
                self.redraw_later()

        def wheel(e):
            up = e.num == 4 or e.delta > 0
            self.memo.yview_scroll(-3 if up else 3, "units")

        self.memo.config(yscrollcommand=scrolled)
        self.memo.bind("<<Modified>>", modified)
        for event in ("<Configure>", "<Map>"):
            self.memo.bind(event, lambda e: self.redraw_later())
        self.gutter.bind("<Button-1>", self.toggle)
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.gutter.bind(event, wheel)

    def build_steps(self, page):
        add = tk.LabelFrame(page, text=" 단계 추가 (선택한 단계 위에 삽입, 없으면 맨 끝) ",
                            bg=BG, fg=TEXT, font=(FONT, 10, "bold"), padx=6, pady=6)
        add.pack(fill="x")
        kinds = (("tap", "클릭"), ("id", "아이디 칸"), ("pw", "비번 칸"), ("swipe", "스와이프"),
                 ("check", "화면 확인"), ("sleep", "긴 대기"), ("loop", "▼ 반복 시작"), ("end", "▲ 반복 끝"))
        for i, (kind, label) in enumerate(kinds):
            self.button(add, label, self.safe(lambda k=kind: self.add(k)),
                        KIND_COLORS[kind], "white", pady=7,
                        font=(FONT, 10, "bold")).grid(
                row=i // 4, column=i % 4, sticky="ew", padx=2, pady=2)
            add.columnconfigure(i % 4, weight=1, uniform="add")
        tk.Checkbutton(page, text="좌표를 찍으면 폰에서도 바로 실행 (다음 화면으로 넘김)",
                       variable=self.live, bg=BG, fg=TEXT, activebackground=BG,
                       font=(FONT, 10)).pack(anchor="w", pady=(5, 2))
        marks_row = tk.Frame(page, bg=BG)
        marks_row.pack(fill="x", pady=(0, 5))
        self.button(marks_row, "◎ 지점 한눈에 보기 (현재 화면에 번호 표시)",
                    self.safe(self.view_marks), ACCENT, "white", pady=7,
                    font=(FONT, 10, "bold")).pack(side="left", expand=True, fill="x", padx=(0, 6))
        tk.Checkbutton(marks_row, text="기존 지점 표시", variable=self.show_marks,
                       bg=BG, fg=TEXT, activebackground=BG,
                       font=(FONT, 10)).pack(side="right")

        detail = tk.LabelFrame(page, text=" 선택한 단계 편집 ", bg=CARD, fg=TEXT,
                               font=(FONT, 10, "bold"), padx=8, pady=6,
                               highlightthickness=1, highlightbackground=BORDER)
        detail.pack(side="bottom", fill="x", pady=(6, 0))
        self.detail_vars = {}
        fields = (("x1", "x1"), ("y1", "y1"), ("x2", "x2"), ("y2", "y2"),
                  ("ms", "스와이프 ms"), ("repeat", "횟수"))
        for i, (key, label) in enumerate(fields):
            tk.Label(detail, text=label, bg=CARD, fg=SUB, font=(FONT, 9)).grid(
                row=0, column=i * 2, padx=(4, 2))
            var = tk.StringVar()
            self.detail_vars[key] = var
            ttk.Entry(detail, textvariable=var, width=7).grid(row=0, column=i * 2 + 1)
        self.button(detail, "적용", self.safe(self.apply_detail), ACCENT, "white",
                    font=(FONT, 10, "bold")).grid(row=0, column=12, padx=(8, 0))
        tk.Label(detail, text="클릭/입력/확인: x1,y1만 사용 · 스와이프: x1,y1→x2,y2, 시간과 횟수",
                 bg=CARD, fg=SUB, font=(FONT, 9)).grid(row=1, column=0, columnspan=13, sticky="w", pady=(5, 0))

        edit = tk.Frame(page, bg=BG)
        edit.pack(side="bottom", fill="x", pady=(6, 0))
        row1 = tk.Frame(edit, bg=BG); row1.pack(fill="x")
        for text, command in (("▲ 위로", lambda: self.move(-1)), ("▼ 아래로", lambda: self.move(1)),
                              ("복제", self.duplicate), ("선택 삭제", self.delete)):
            self.button(row1, text, self.safe(command), pady=6).pack(side="left", padx=(0, 4))
        self.button(row1, "전부 지우기", self.safe(self.clear), fg=DANGER, pady=6).pack(side="right")
        row2 = tk.Frame(edit, bg=BG); row2.pack(fill="x", pady=(6, 0))
        self.button(row2, "선택만 1회", self.safe(lambda: self.test_selected(True)),
                    EMERALD, "white", pady=8, font=(FONT, 11, "bold")).pack(
                        side="left", expand=True, fill="x", padx=(0, 4))
        self.button(row2, "선택만 무한반복", self.safe(lambda: self.test_selected(False)),
                    ACCENT, "white", pady=8, font=(FONT, 11, "bold")).pack(
                        side="left", expand=True, fill="x")

        body = tk.Frame(page, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        body.pack(fill="both", expand=True)
        scroll = ttk.Scrollbar(body)
        scroll.pack(side="right", fill="y")
        self.box = ttk.Treeview(body, columns=("no", "kind", "detail"), show="headings",
                                selectmode="extended", yscrollcommand=scroll.set)
        scroll.config(command=self.box.yview)
        self.box.heading("no", text="번호")
        self.box.heading("kind", text="종류")
        self.box.heading("detail", text="좌표 / 설정")
        self.box.column("no", width=52, anchor="center", stretch=False)
        self.box.column("kind", width=150, stretch=False)
        self.box.column("detail", width=360)
        for kind, color in KIND_COLORS.items():
            self.box.tag_configure(kind, foreground=color)
        self.box.tag_configure("alt", background="#f1f5f9")
        self.box.pack(side="left", fill="both", expand=True)
        self.box.bind("<<TreeviewSelect>>", lambda e: self.load_detail())
        self.refresh()

    def selected_indices(self):
        return sorted(int(iid) for iid in self.box.selection())

    def select_indices(self, indices):
        self.box.selection_set([str(i) for i in indices])
        if indices:
            self.box.see(str(indices[-1]))

    def step_detail(self, step):
        kind, at = step[0], step[1:]
        if kind == "swipe" and len(at) >= 4:
            ms = at[4] if len(at) > 4 else 500
            repeat = at[5] if len(at) > 5 else 1
            return f"({at[0]},{at[1]}) → ({at[2]},{at[3]}) · {ms}ms · {repeat}회"
        if kind in ("tap", "id", "pw", "check") and len(at) >= 2:
            return f"({at[0]}, {at[1]})"
        if kind == "sleep":
            return "설정의 긴 대기 시간"
        if kind == "loop":
            return "아래 단계들을 반복 횟수만큼"
        return ""

    def load_detail(self):
        picked = self.selected_indices()
        values = {"x1": "", "y1": "", "x2": "", "y2": "", "ms": "", "repeat": ""}
        if len(picked) == 1:
            step = self.steps[picked[0]]
            at = step[1:]
            if step[0] in ("tap", "id", "pw", "check") and len(at) >= 2:
                values["x1"], values["y1"] = str(at[0]), str(at[1])
            elif step[0] == "swipe" and len(at) >= 4:
                values.update(x1=str(at[0]), y1=str(at[1]), x2=str(at[2]), y2=str(at[3]),
                              ms=str(at[4] if len(at) > 4 else 500),
                              repeat=str(at[5] if len(at) > 5 else 1))
        for key, var in self.detail_vars.items():
            var.set(values[key])

    def apply_detail(self):
        picked = self.selected_indices()
        if len(picked) != 1:
            raise ValueError("편집할 단계를 하나만 선택하세요.")
        i = picked[0]
        step = list(self.steps[i])
        kind = step[0]
        def num(key):
            return int(self.detail_vars[key].get())
        if kind in ("tap", "id", "pw", "check"):
            step[1], step[2] = num("x1"), num("y1")
        elif kind == "swipe":
            ms, repeat = num("ms"), num("repeat")
            if ms < 100 or repeat < 1:
                raise ValueError("스와이프 시간은 100ms 이상, 횟수는 1 이상이어야 합니다.")
            step = ["swipe", num("x1"), num("y1"), num("x2"), num("y2"), ms, repeat]
        else:
            raise ValueError("이 단계는 편집할 좌표가 없습니다.")
        self.steps[i] = step
        self.changed()
        self.select_indices([i])
        self.status.config(text=f"{i + 1}번 단계를 수정했습니다")

    def duplicate(self):
        picked = self.selected_indices()
        if not picked:
            raise ValueError("복제할 단계를 선택하세요.")
        for offset, i in enumerate(picked):
            self.steps.insert(i + 1 + offset, list(self.steps[i]))
        self.changed()
        self.select_indices([i + 1 + offset for offset, i in enumerate(picked)])

    def test_selected(self, once=True):
        picked = self.selected_indices()
        if not picked:
            raise ValueError("실행할 단계를 선택하세요.")
        chosen = [(i + 1, self.steps[i]) for i in picked if self.steps[i][0] not in ("loop", "end")]
        if not chosen:
            raise ValueError("실행할 동작을 선택하세요.")
        v = {key: var.get() for key, var in self.vars.items()}
        user = pw = ""
        if any(step[0] in ("id", "pw") for _, step in chosen):
            n, line = next(self.checked_lines(), (0, ""))
            if not n:
                raise ValueError("체크한 줄이 없습니다.")
            user, pw = split_line(line, v["common"])
        self.limit = float(v["limit"])
        self.launch_worker(self.run_repeat,
                           (chosen, user, pw, float(v["gap"]), float(v["wait"]),
                            float(v["load"]), float(v["typing"]), int(v["size"]), once))

    def build_settings(self, page):
        groups = (("앱", (("pkg", "앱 패키지명"), ("common", "공통 비밀번호"))),
                  ("대기 시간 (초)", (("wait", "클릭 후"), ("gap", "스와이프 후"), ("load", "긴 대기"),
                                   ("limit", "화면 확인 제한시간"))),
                  ("입력 · 반복", (("typing", "입력 간격(초)"), ("size", "한 번에 입력할 글자 수"),
                                ("count", "반복 횟수"), ("swipe_ms", "스와이프 기본 시간(ms)"))))
        for title, fields in groups:
            frame = tk.LabelFrame(page, text=f" {title} ", bg=BG, padx=10, pady=6)
            frame.pack(fill="x", pady=(0, 8))
            frame.columnconfigure(1, weight=1)
            for i, (key, label) in enumerate(fields):
                tk.Label(frame, text=label, bg=BG, width=20, anchor="w").grid(row=i, column=0, pady=2)
                ttk.Entry(frame, textvariable=self.vars[key],
                          show="*" if key == "common" else "").grid(row=i, column=1, sticky="ew")
            if title == "앱":
                self.button(frame, "현재 앱 가져오기", self.safe(self.current_app)).grid(
                    row=2, column=1, sticky="w", pady=(4, 0))
                tk.Checkbutton(frame, text="매 사이클마다 앱 실행", variable=self.relaunch, bg=BG,
                               activebackground=BG).grid(row=3, column=1, sticky="w")

    def safe(self, fn):
        def run():
            try:
                fn()
            except Exception as e:
                messagebox.showerror("오류", str(e))
        return run

    def save(self):
        data = {k: v.get() for k, v in self.vars.items()}
        data.update(steps=self.steps, live=self.live.get(), relaunch=self.relaunch.get(),
                    show_marks=self.show_marks.get(), show_labels=self.show_labels.get(), precise=self.precise.get(),
                    memo=self.memo.get("1.0", "end-1c"),
                    off=[n for n in range(1, self.line_count() + 1) if not self.checked(n)],
                    auto_off=self.auto_off.get(),
                    fail=[n for n in range(1, self.line_count() + 1) if self.failed(n)], preset=self.preset.get())
        write_json(CFG, data)

    def list_presets(self):
        self.preset_box["values"] = sorted(load_presets())

    def preset_name(self):
        name = self.preset.get().strip()
        if not name:
            raise ValueError("프리셋 이름을 입력하거나 목록에서 고르세요.")
        return name

    def new_preset(self):
        """순서 목록과 설정값을 처음 상태로 되돌린다. 메모장과 체크 상태는 그대로 둔다."""
        if self.worker and self.worker.is_alive():
            return
        if not messagebox.askyesno("확인", "순서와 설정을 비우고 새로 만들까요?\n저장하지 않은 내용은 사라집니다."):
            return
        for key, var in self.vars.items():
            var.set(self.defaults[key])
        self.live.set(True)
        self.relaunch.set(False)
        self.steps = []
        self.preset.set("")
        self.changed()
        self.refresh_speed_buttons()
        self.status.config(text="새 프리셋: 설정 후 이름을 입력하고 저장하세요")

    def save_preset(self):
        """순서 목록과 설정값을 저장한다. 메모장과 체크 상태는 넣지 않는다."""
        name, presets = self.preset_name(), load_presets()
        if name in presets and not messagebox.askyesno("확인", f"'{name}' 프리셋을 덮어쓸까요?"):
            return
        data = {k: v.get() for k, v in self.vars.items() }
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
            if key in data:
                var.set(data[key])
        self.live.set(data.get("live", True))
        self.relaunch.set(data.get("relaunch", False))
        self.steps = [list(step) for step in data.get("steps", [])]
        self.preset.set(name)
        self.changed()
        self.refresh_speed_buttons()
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
        self.box.delete(*self.box.get_children())
        in_loop = False
        for i, step in enumerate(self.steps):
            kind = step[0]
            if kind == "end":
                in_loop = False
            indent = "    " if in_loop else ""
            tags = (kind, "alt") if i % 2 else (kind,)
            self.box.insert("", "end", iid=str(i), tags=tags,
                            values=(i + 1, indent + NAMES[kind], self.step_detail(step)))
            if kind == "loop":
                in_loop = True

    def changed(self):
        self.refresh()
        self.save()

    def insert(self, step):
        """선택한 단계가 있으면 그 위에, 없으면 맨 끝에 넣는다. 선택은 유지한다."""
        picked = self.selected_indices()
        at = picked[0] if picked else len(self.steps)
        self.steps.insert(at, step)
        self.changed()
        if picked:
            self.select_indices([at + 1])
        elif self.steps:
            self.box.see(str(len(self.steps) - 1))

    def record(self, step):
        """목록에 넣고, 켜져 있으면 폰에서도 한 번 실행해 다음 화면으로 넘긴다."""
        self.insert(step)
        if self.live.get() and step[0] != "check":
            # 찍으면서 바로 실행할 때도 같은 배속으로 움직인다
            kind, *at = step
            speed = self._parse_speed()
            if kind == "swipe":
                if self.precise.get():
                    precise_swipe(*at[:4])
                else:
                    ms = at[4] if len(at) > 4 else 500
                    adb("shell", "input", "swipe", *map(str, at[:4]),
                        str(max(50, int(ms / speed))))
            else:
                adb("shell", "input", "swipe", *map(str, at), *map(str, at),
                    str(max(10, int(100 / speed))))

    def delete(self):
        for i in reversed(self.selected_indices() or (len(self.steps) - 1,)):
            if 0 <= i < len(self.steps):
                del self.steps[i]
        self.changed()

    def move(self, d):
        """선택한 단계들을 한 칸 위(-1)나 아래(1)로 옮긴다. 선택은 따라간다."""
        picked = self.selected_indices()
        if not picked or picked[0] + d < 0 or picked[-1] + d >= len(self.steps):
            return
        for i in picked if d < 0 else reversed(picked):
            self.steps[i], self.steps[i + d] = self.steps[i + d], self.steps[i]
        self.changed()
        self.select_indices([i + d for i in picked])

    def clear(self):
        if messagebox.askyesno("확인", "순서를 전부 지울까요?"):
            self.steps = []
            self.changed()

    def add(self, kind):
        if kind in ("sleep", "loop", "end"):
            self.insert([kind])
        elif kind == "swipe":
            self.pick_swipe()
        elif kind == "check":
            def chosen(p):
                x, y = p
                colors = []
                for dy in OFFSETS:
                    for dx in OFFSETS:
                        px = min(max(x + dx, 0), self.shot.width() - 1)
                        py = min(max(y + dy, 0), self.shot.height() - 1)
                        colors.append(list(self.shot.get(px, py)))
                self.record(["check", x, y, colors])
            self.pick("이 화면에만 있는 로고·버튼의 가장자리를 클릭하세요", chosen)
        else:
            self.pick("누를 지점을 클릭하세요",
                      lambda p: self.record([kind, *p]))

    def screenshot(self):
        img = tk.PhotoImage(data=adb("exec-out", "screencap", "-p"))
        return img

    def _draw_marks(self, canvas, k, w, h):
        """이미 만든 단계들을 화면 위에 번호로 표시한다. 클릭 판정용 위치 목록을 돌려준다."""
        hits = []
        selected = set(self.selected_indices()) if hasattr(self, "box") else set()
        short = {"tap": "클릭", "id": "아이디", "pw": "비번", "check": "화면확인"}

        def label(x, y, text, anchor="w"):
            y = min(max(y, 12), h - 12)
            tid = canvas.create_text(x, y, text=text, anchor=anchor, fill="white",
                                     font=(FONT, 9, "bold"), tags="marks")
            box = canvas.bbox(tid)
            if box:
                rid = canvas.create_rectangle(box[0] - 4, box[1] - 2, box[2] + 4, box[3] + 2,
                                              fill=NAVY, outline="", tags="marks")
                canvas.tag_lower(rid, tid)

        def badge(cx, cy, number, color, is_selected):
            if is_selected:  # 목록에서 선택한 단계는 노란 테두리로 크게
                canvas.create_oval(cx - 19, cy - 19, cx + 19, cy + 19,
                                   outline="#facc15", width=4, tags="marks")
            canvas.create_oval(cx - 13, cy - 13, cx + 13, cy + 13,
                               fill=color, outline="white", width=2, tags="marks")
            canvas.create_text(cx, cy, text=str(number), fill="white",
                               font=(FONT, 10, "bold"), tags="marks")

        for i, step in enumerate(self.steps):
            kind, at = step[0], step[1:]
            color = KIND_COLORS.get(kind, ACCENT)
            if kind in short and len(at) >= 2:
                cx, cy = at[0] / k, at[1] / k
                badge(cx, cy, i + 1, color, i in selected)
                hits.append((i, cx, cy))
                if self.show_labels.get():
                    text = f"{i + 1}번 {short[kind]} ({at[0]},{at[1]})"
                    if cx > w - 190:
                        label(cx - 18, cy, text, anchor="e")
                    else:
                        label(cx + 18, cy, text)
            elif kind == "swipe" and len(at) >= 4:
                x1, y1, x2, y2 = (v / k for v in at[:4])
                repeat = at[5] if len(at) > 5 else 1
                canvas.create_line(x1, y1, x2, y2, fill="white", width=8,
                                   arrow="last", arrowshape=(18, 22, 8), tags="marks")
                canvas.create_line(x1, y1, x2, y2, fill=color, width=4,
                                   arrow="last", arrowshape=(16, 20, 7), tags="marks")
                canvas.create_oval(x1 - 6, y1 - 6, x1 + 6, y1 + 6,
                                   fill="white", outline=color, width=3, tags="marks")
                mx, my = (x1 + x2) / 2, (y1 + y2) / 2
                badge(mx, my, i + 1, color, i in selected)
                hits += [(i, mx, my), (i, x1, y1), (i, x2, y2)]
                if self.show_labels.get():
                    text = f"{i + 1}번 스와이프 {repeat}회 ({at[0]},{at[1]})→({at[2]},{at[3]})"
                    ly = my - 26 if my > 44 else my + 26
                    if mx < 130:
                        label(mx + 18, ly, text)
                    elif mx > w - 130:
                        label(mx - 18, ly, text, anchor="e")
                    else:
                        label(mx, ly, text, anchor="center")
        return hits

    def _screen_window(self, title, img=None):
        """폰 화면 + 실시간 좌표 + 기존 지점 표시 창을 만든다."""
        img = self.shot = img or self.screenshot()
        k = max(1, -(-img.height() // max(200, self.root.winfo_screenheight() - 170)))
        small = img.subsample(k)
        w, h = small.width(), small.height()
        win = tk.Toplevel(self.root)
        win.title(title)
        win.geometry("+0+0")

        bar = tk.Frame(win, bg=NAVY, padx=8, pady=6)
        bar.pack(fill="x")
        coord = tk.Label(bar, text="x=—  y=—", bg="white", fg=TEXT,
                         font=(FONT, 12, "bold"), padx=10, pady=3, width=15)
        coord.pack(side="left")
        info = tk.Label(bar, text="", bg=NAVY, fg="white", anchor="w",
                        font=(FONT, 10, "bold"))
        info.pack(side="left", padx=8, fill="x", expand=True)

        canvas = tk.Canvas(win, width=w, height=h, bd=0,
                           highlightthickness=0, cursor="crosshair")
        canvas.pack()
        canvas.create_image(0, 0, anchor="nw", image=small)
        canvas.image = small
        vline = canvas.create_line(0, 0, 0, h, fill="#f59e0b", width=1,
                                   dash=(4, 4), tags="overlay")
        hline = canvas.create_line(0, 0, w, 0, fill="#f59e0b", width=1,
                                   dash=(4, 4), tags="overlay")

        hits = []

        def redraw():
            canvas.delete("marks")
            hits.clear()
            if self.show_marks.get():
                hits.extend(self._draw_marks(canvas, k, w, h))
            canvas.tag_raise("overlay")

        def toggled():
            redraw()
            self.save()

        bar2 = tk.Frame(win, bg=CARD, padx=8, pady=3)
        bar2.pack(fill="x")
        tk.Checkbutton(bar2, text="기존 지점 표시", variable=self.show_marks,
                       command=toggled, bg=CARD, activebackground=CARD,
                       font=(FONT, 10, "bold")).pack(side="left")
        tk.Checkbutton(bar2, text="좌표 글자", variable=self.show_labels,
                       command=toggled, bg=CARD, activebackground=CARD,
                       font=(FONT, 10, "bold")).pack(side="left", padx=(4, 0))
        tk.Label(win, text="파랑 클릭 · 보라 아이디/비번 · 초록 스와이프➜ · 주황 화면확인 · 노란 테두리=선택한 단계",
                 bg=CARD, fg=SUB, font=(FONT, 9), wraplength=w, pady=3).pack(fill="x")

        def clamp(e):
            return min(max(e.x, 0), w - 1), min(max(e.y, 0), h - 1)

        def motion(e):
            x, y = clamp(e)
            coord.config(text=f"x={x * k}  y={y * k}")
            canvas.coords(vline, x, 0, x, h)
            canvas.coords(hline, 0, y, w, y)
            canvas.tag_raise("overlay")

        canvas.bind("<Motion>", motion)
        win.bind("<Escape>", lambda e: win.destroy())
        canvas.focus_set()
        redraw()
        return {"win": win, "canvas": canvas, "k": k, "w": w, "h": h,
                "coord": coord, "info": info, "bar2": bar2, "hits": hits,
                "redraw": redraw, "clamp": clamp}

    def view_marks(self, img=None):
        """현재 폰 화면 위에 모든 클릭/스와이프 지점을 번호로 한눈에 보여준다."""
        s = self._screen_window("지점 한눈에 보기 — 번호를 클릭하면 목록에서 선택 (Esc 닫기)", img)
        win, canvas, info, hits = s["win"], s["canvas"], s["info"], s["hits"]
        info.config(text="번호 클릭 = 목록에서 선택" if self.steps
                    else "아직 만든 단계가 없습니다")

        def refresh():
            new = self.screenshot()
            win.destroy()
            self.view_marks(new)
        self.button(s["bar2"], "화면 새로고침", self.safe(refresh),
                    pady=2).pack(side="right")

        def clicked(e):
            x, y = s["clamp"](e)
            near = [(abs(x - hx) + abs(y - hy), i) for i, hx, hy in hits
                    if abs(x - hx) <= 26 and abs(y - hy) <= 26]
            if not near:
                info.config(text="가까운 번호가 없습니다. 번호 동그라미를 클릭하세요")
                return
            i = min(near)[1]
            self.select_indices([i])
            text = f"{i + 1}번 {NAMES[self.steps[i][0]]} 선택됨 · {self.step_detail(self.steps[i])}"
            info.config(text=text)
            self.status.config(text=text)
            s["redraw"]()  # 선택한 단계에 노란 테두리
        canvas.bind("<Button-1>", clicked)

    def pick(self, title, then):
        s = self._screen_window(title + " (Esc 취소)")
        s["info"].config(text="클릭하면 그 좌표가 추가됩니다")

        def clicked(e):
            x, y = s["clamp"](e)
            s["win"].destroy()
            self.safe(lambda: then([x * s["k"], y * s["k"]]))()
        s["canvas"].bind("<Button-1>", clicked)

    def pick_swipe(self):
        """스크린샷 위에서 드래그 제스처 또는 마우스 휠로 스와이프 좌표를 추가한다."""
        s = self._screen_window("드래그: 시작→끝 / 휠: 커서 위치에서 스크롤 스와이프 (Esc 취소)")
        win, canvas, k, info = s["win"], s["canvas"], s["k"], s["info"]
        info.config(text="드래그 = 시작→끝 · 휠 = 스와이프")
        state = {"start": None, "line": None, "wheel": 0, "pos": None,
                 "job": None, "done": False}

        def cleanup():
            if state["job"]:
                win.after_cancel(state["job"])
                state["job"] = None
            for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                win.unbind_all(event)

        def finish(a, b, repeat=1):
            if state["done"]:
                return
            state["done"] = True
            cleanup()
            win.destroy()
            self.safe(lambda: self.record(
                ["swipe", a[0] * k, a[1] * k, b[0] * k, b[1] * k,
                 int(float(self.vars["swipe_ms"].get())), repeat]))()

        def press(e):
            state["start"] = s["clamp"](e)
            if state["line"]:
                canvas.delete(state["line"])
            state["line"] = canvas.create_line(*state["start"], *state["start"],
                                               fill="#f59e0b", width=4,
                                               arrow="last", tags="overlay")

        def drag(e):
            if state["line"] and state["start"]:
                x, y = s["clamp"](e)
                canvas.coords(state["line"], *state["start"], x, y)
                sx, sy = state["start"]
                info.config(text=f"시작 ({sx * k},{sy * k}) → 현재 ({x * k},{y * k})")

        def release(e):
            if not state["start"]:
                return
            x, y = s["clamp"](e)
            if abs(x - state["start"][0]) > 10 or abs(y - state["start"][1]) > 10:
                finish(state["start"], (x, y))
            else:
                if state["line"]:
                    canvas.delete(state["line"])
                    state["line"] = None
                state["start"] = None
                info.config(text="너무 짧습니다. 시작점에서 끝점까지 드래그하세요")

        def wheel(e):
            if e.widget is not canvas or state["done"]:
                return
            # 휠 한 칸(120) = 스와이프 1회. 방향은 휠과 반대로 (화면 스크롤 방향 기준)
            steps = int(e.delta / 120) if e.delta else (1 if e.num == 4 else -1)
            if steps == 0:
                steps = 1 if e.delta > 0 else -1
            state["wheel"] += steps
            x, y = state["pos"] = s["clamp"](e)
            dist = s["h"] // 3
            if state["wheel"] > 0:   # 휠 위로 = 위에서 아래로 스와이프
                a, b = (x, max(y - dist // 2, 0)), (x, min(y + dist // 2, s["h"] - 1))
            else:                    # 휠 아래로 = 아래에서 위로 스와이프
                a, b = (x, min(y + dist // 2, s["h"] - 1)), (x, max(y - dist // 2, 0))
            if state["line"]:
                canvas.coords(state["line"], *a, *b)
            else:
                state["line"] = canvas.create_line(*a, *b, fill="#f59e0b", width=4,
                                                   arrow="last", tags="overlay")
            canvas.tag_raise("overlay")
            info.config(text=f"휠 {abs(state['wheel'])}회 "
                             f"({a[0] * k},{a[1] * k})→({b[0] * k},{b[1] * k})")
            if state["job"]:
                win.after_cancel(state["job"])
            count = abs(state["wheel"])
            state["job"] = win.after(600, lambda: finish(a, b, count))

        canvas.bind("<ButtonPress-1>", press)
        canvas.bind("<B1-Motion>", drag)
        canvas.bind("<ButtonRelease-1>", release)
        win.bind_all("<MouseWheel>", wheel)
        win.bind_all("<Button-4>", wheel)
        win.bind_all("<Button-5>", wheel)
        win.bind("<Escape>", lambda e: (cleanup(), win.destroy()))
        win.protocol("WM_DELETE_WINDOW", lambda: (cleanup(), win.destroy()))
        canvas.focus_set()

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

    def line_count(self):
        return int(self.memo.index("end-1c").split(".")[0])

    def checked(self, n):
        """해제한 줄에만 'off' 태그를 붙인다. 태그는 줄을 넣고 지워도 따라다닌다."""
        span = f"{n}.0", f"{n}.0 lineend+1c"
        return "off" not in self.memo.tag_names(span[0]) and not self.memo.tag_nextrange("off", *span)

    def set_checked(self, n, on):
        change = self.memo.tag_remove if on else self.memo.tag_add
        change("off", f"{n}.0", f"{n}.0 lineend+1c")

    def failed(self, n):
        span = f"{n}.0", f"{n}.0 lineend+1c"
        return "fail" in self.memo.tag_names(span[0]) or bool(self.memo.tag_nextrange("fail", *span))

    def set_failed(self, n, on):
        change = self.memo.tag_add if on else self.memo.tag_remove
        change("fail", f"{n}.0", f"{n}.0 lineend+1c")

    def check_failed(self):
        if self.busy():
            return
        lines = [n for n in range(1, self.line_count() + 1) if self.failed(n)]
        if not lines:
            raise ValueError("실패한 줄이 없습니다.")
        for n in range(1, self.line_count() + 1):
            self.set_checked(n, n in lines)
        self.redraw()
        self.save()

    def filled(self, n):
        return bool(self.memo.get(f"{n}.0", f"{n}.0 lineend").strip())

    def redraw_later(self):
        self.root.after_idle(self.redraw)

    def redraw(self):
        """보이는 줄 옆에 체크박스를 그리고 체크 개수를 갱신한다."""
        total = on = 0
        for n in range(1, self.line_count() + 1):
            if not self.filled(n):
                self.set_checked(n, True)  # 빈 줄에 새로 쓰면 체크된 상태로 시작
                self.set_failed(n, False)
            else:
                total += 1
                on += self.checked(n)
        self.count_label.config(text=f"체크 {on} / {total}")
        self.gutter.delete("all")
        first = int(self.memo.index("@0,0").split(".")[0])
        for n in range(first, self.line_count() + 1):
            info = self.memo.dlineinfo(f"{n}.0")
            if not info:
                if n == first:
                    continue
                break
            if not self.filled(n):
                continue
            y = info[1] + info[3] // 2
            self.gutter.create_rectangle(6, y - 7, 20, y + 7, fill="white", outline="#555")
            if self.checked(n):
                self.gutter.create_line(8, y, 12, y + 4, 18, y - 4, width=2, fill=ACCENT)

    def busy(self):
        return self.worker is not None and self.worker.is_alive()

    def toggle(self, event):
        if self.busy():
            return
        n = int(self.memo.index(f"@0,{event.y}").split(".")[0])
        info = self.memo.dlineinfo(f"{n}.0")
        if info and info[1] <= event.y < info[1] + info[3] and self.filled(n):
            self.set_checked(n, not self.checked(n))
            self.redraw()
            self.save()

    def check_all(self, on):
        if self.busy():
            return
        for n in range(1, self.line_count() + 1):
            self.set_checked(n, on)
        self.redraw()
        self.save()

    def test(self):
        """1개 선택: 거기서부터 끝까지 한 번. 여러 개 선택: 선택한 것만 정지할 때까지 반복."""
        picked = self.selected_indices()
        if not picked:
            raise ValueError("시작할 단계를 목록에서 선택하세요.")
        self.start(testing=True)

    def start(self, testing=False):
        """시작은 선택과 무관하게 처음부터, 체크한 줄만 실행한다."""
        if self.worker and self.worker.is_alive():
            return
        picked = self.selected_indices() if testing else ()
        first_step = picked[0] + 1 if picked else 1
        v = {key: var.get() for key, var in self.vars.items()}
        count = int(v["count"])
        gap, wait, load = float(v["gap"]), float(v["wait"]), float(v["load"])
        self.limit = float(v["limit"])
        if count < 0 or min(gap, wait, load, self.limit) < 0:
            raise ValueError("숫자 설정을 확인하세요.")
        if not self.steps:
            raise ValueError("클릭 순서를 먼저 추가하세요.")
        typing, size = float(v["typing"]), int(v["size"])
        if float(v["swipe_ms"]) < 100:
            raise ValueError("스와이프 기본 시간은 100ms 이상이어야 합니다.")
        if typing < 0 or size < 1:
            raise ValueError("입력 간격은 0 이상, 글자 수는 1 이상이어야 합니다.")
        repeat = len(picked) > 1
        if repeat:  # 반복 시작/끝 표시는 동작이 아니므로 뺀다
            chosen = [(i + 1, self.steps[i]) for i in picked if self.steps[i][0] not in ("loop", "end")]
            if not chosen:
                raise ValueError("반복할 동작을 선택하세요.")
            user = pw = ""
            if any(step[0] in ("id", "pw") for _, step in chosen):
                n, line = next(self.checked_lines(), (0, ""))
                if not n:
                    raise ValueError("체크한 줄이 없습니다.")
                user, pw = split_line(line, v["common"])
                if not user or not pw or not all(t.isascii() and t.isprintable() for t in (user, pw)):
                    raise ValueError(f"{n}번째 줄의 아이디/비밀번호를 확인하세요.")
            self.launch_worker(self.run_repeat, (chosen, user, pw, gap, wait, load, typing, size))
            return
        plan = expand(self.steps, count)  # 반복 짝 확인
        if not any(i >= first_step for i, _, _ in plan):
            raise ValueError("선택한 단계 뒤에 실행할 동작이 없습니다.")
        jobs = []
        for n, line in self.checked_lines():
            user, pw = split_line(line, v["common"])
            if not user or not pw:
                raise ValueError(f"{n}번째 줄의 아이디/비밀번호를 확인하세요.")
            if not all(t.isascii() and t.isprintable() for t in (user, pw)):
                raise ValueError(f"{n}번째 줄에 영문 외 문자가 있습니다.")
            jobs.append((n, user, pw))
        if not jobs:
            raise ValueError("체크한 줄이 없습니다.")
        if testing:
            jobs = jobs[:1]
        args = (jobs, count, gap, wait, load, v["pkg"].strip(), self.relaunch.get(),
                list(self.steps), first_step, typing, size, testing)
        self.launch_worker(self.run, args)

    def checked_lines(self):
        """체크한 줄의 (줄 번호, 내용)."""
        lines = self.memo.get("1.0", "end-1c").split("\n")
        return ((n, line) for n, line in enumerate(lines, 1) if line.strip() and self.checked(n))

    def launch_worker(self, target, args):
        adb("get-state")  # 연결 확인
        self._speed = self._parse_speed()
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
        elif kind == "check":
            self.wait_screen(*at)
        else:  # swipe: at = [x1, y1, x2, y2, 시간ms?, 횟수?]
            ms = int(at[4]) if len(at) > 4 else 500
            repeat = int(at[5]) if len(at) > 5 else 1
            # 스와이프 시간 자체도 배속으로 나눈다. 50ms 아래는 튕김(플링)이
            # 너무 커져 멈추는 위치가 달라지므로 거기서만 멈춘다.
            effective_ms = max(50, int(ms / self.speed_factor()))
            for r in range(repeat):
                self.pause(0)
                if self.precise.get():
                    # 정밀 모드: 배속과 무관하게 항상 같은 거리만 움직인다
                    precise_swipe(*at[:4])
                else:
                    adb("shell", "input", "swipe", *map(str, at[:4]), str(effective_ms))
                if r + 1 < repeat:
                    self.pause(gap)
            self.pause(gap)

    def wait_screen(self, x, y, colors):
        """저장한 화면이 보이면 바로 넘어가고, 제한시간이 지나면 실패로 처리한다."""
        end = time.monotonic() + self.limit
        while True:
            self.pause(0)
            if matches(adb("exec-out", "screencap"), x, y, colors):
                return
            if time.monotonic() >= end:
                raise ScreenTimeout
            self.pause(max(0.05, 0.2 / self.speed_factor()), scaled=False)

    def run_repeat(self, chosen, user, pw, gap, wait, load, typing, size, once=False):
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
                if once:
                    result = "선택 단계 1회 실행 완료"
                    break
        except InterruptedError:
            pass
        except ScreenTimeout:
            result = "화면 확인 실패: 제한시간 안에 화면이 나오지 않았습니다"
        except Exception as e:
            result = f"오류: {e}"
        self.ui(lambda: self.finish(result))

    def ui(self, fn):
        self.root.after(0, fn)

    def mark(self, n, message):
        self.highlight(n)
        self.status.config(text=message)

    def pause(self, sec, scaled=True):
        if scaled and sec > 0:
            sec = sec / self.speed_factor()
        if self.stop.wait(sec):
            raise InterruptedError

    def tap(self, p, wait):
        self.pause(0)
        hold = max(10, int(100 / self.speed_factor()))
        adb("shell", "input", "swipe", *map(str, p), *map(str, p), str(hold))
        self.pause(wait)

    def launch(self, pkg, wait):
        if pkg:
            adb("shell", "monkey", "-p", quote(pkg), "-c", "android.intent.category.LAUNCHER", "1")
            self.pause((wait + 1.0) / self.speed_factor(), scaled=False)

    def type_into(self, p, text, wait, typing, size):
        self.tap(p, wait)
        adb("shell", "input", "keyevent", "123")  # 커서를 끝으로
        adb("shell", "input", "keyevent", *["67"] * 60)  # 남아 있는 글자 지우기
        self.pause(max(0.05, 0.5 / self.speed_factor()), scaled=False)  # 지우기가 끝난 뒤에 입력
        for k in range(0, len(text), size):  # 여러 글자를 한 번에 보내면 빠질 수 있다
            for part in chunks(text[k:k + size]):
                adb("shell", "input", "text", quote(part))
            self.pause(typing)
        self.pause(wait)

    def done(self, n):
        self.set_failed(n, False)
        if self.auto_off.get():
            self.set_checked(n, False)
        self.redraw()
        self.save()

    def fail(self, n):
        self.set_failed(n, True)
        try:
            path = os.path.join(HERE, f"fail_line{n}_{time.strftime('%H%M%S')}.png")
            with open(path, "wb") as f:
                f.write(adb("exec-out", "screencap", "-p"))
            self.status.config(text=f"{n}번째 줄 실패 화면 저장: {os.path.basename(path)}")
        except Exception:
            pass
        self.save()

    def run(self, jobs, count, gap, wait, load, pkg, relaunch, steps, first_step, typing, size, testing):
        failures = streak = 0
        try:
            resume = first_step > 1  # 중간부터 할 때는 지금 화면을 그대로 쓴다
            if not relaunch and not testing and not resume:
                self.launch(pkg, wait)
            restart = False
            for n, user, pw in jobs:
                self.ui(lambda n=n: self.mark(n, f"{n}번째 줄 진행 중"))
                if restart:  # 실패하면 어느 화면인지 모르므로 앱을 껐다 켠다
                    adb("shell", "am", "force-stop", quote(pkg))
                if (relaunch or restart) and not testing and not resume:
                    self.launch(pkg, wait)
                restart = False
                plan = expand(steps, count)
                if testing or resume:
                    plan = plan[next(k for k, p in enumerate(plan) if p[0] >= first_step):]
                    resume = False  # 다음 아이디부터는 처음부터
                try:
                    for k, (i, r, (kind, *at)) in enumerate(plan):
                        text = f"{n}번째 줄 - {i}번 {NAMES[kind]}" + (f" (반복 {r}/{count})" if r else "")
                        self.ui(lambda text=text: self.status.config(text=text))
                        # 바로 뒤가 화면 확인이면 고정 대기를 건너뛴다
                        nxt = plan[k + 1][2][0] if k + 1 < len(plan) else ""
                        self.do(kind, at, user, pw, gap if nxt != "check" else 0,
                                wait if nxt != "check" else 0, load, typing, size)
                except ScreenTimeout:
                    failures += 1
                    streak += 1
                    self.ui(lambda n=n: self.fail(n))
                    if testing:
                        break
                    if not pkg:
                        raise RuntimeError(f"{n}번째 줄 화면 확인 실패. 앱 패키지명을 설정하면 다음 줄로 넘어갑니다.")
                    if streak >= 3:
                        raise RuntimeError("3줄 연속 실패해서 멈췄습니다. 화면 확인 단계를 점검하세요.")
                    restart = True
                    continue
                streak = 0
                if not testing:  # 테스트는 다음 줄로 넘기지 않는다
                    self.ui(lambda n=n: self.done(n))  # 순서가 모두 끝나야 완료
            result = "테스트 완료" if testing else "모든 줄 완료"
            if failures:
                result = f"{'테스트' if testing else '실행'} 끝: 실패 {failures}줄"
        except InterruptedError:
            result = "정지됨"
        except Exception as e:
            result = f"오류: {e}"
        self.ui(lambda: self.finish(result))

    def finish(self, message):
        self._speed = None  # 다음 실행은 그때 고른 배속으로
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
