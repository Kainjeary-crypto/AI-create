import json, os, random, shutil, subprocess, threading
import tkinter as tk
from tkinter import messagebox

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(HERE, "settings.json")
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
POINTS = [("a", "A: 스와이프 후 누를 곳"), ("b", "B: 입력칸"), ("c", "C: 확인 버튼"), ("d", "D: 뒤로가기 지점")]


def tool(name):
    local = os.path.join(HERE, name + ".exe")
    return local if os.path.exists(local) else (shutil.which(name) or name)


def adb(*args):
    r = subprocess.run([tool("adb"), *args], capture_output=True, timeout=30, creationflags=NOWIN)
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


class App:
    def __init__(self, root):
        self.root, self.stop = root, threading.Event()
        self.worker, self.size, self.points = None, None, {}
        root.title("휴대폰 자동화")
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"520x{sh - 100}+{sw - 530}+0")

        cfg = {}
        if os.path.exists(CFG):
            with open(CFG, encoding="utf-8") as f:
                cfg = json.load(f)
        self.points = cfg.get("points", {})

        top = tk.Frame(root)
        top.pack(fill="x", padx=8, pady=4)
        self.vars = {}
        fields = [("pkg", "앱 패키지명", ""), ("min", "스와이프 최소", "5"), ("max", "스와이프 최대", "10"),
                  ("wait", "동작 간격(초)", "1.5"), ("line", "다음에 쓸 줄", "1")]
        for i, (key, label, default) in enumerate(fields):
            tk.Label(top, text=label).grid(row=i, column=0, sticky="w")
            self.vars[key] = tk.StringVar(value=cfg.get(key, default))
            tk.Entry(top, textvariable=self.vars[key], width=30).grid(row=i, column=1, sticky="w")
        tk.Button(top, text="현재 앱 가져오기", command=self.safe(self.current_app)).grid(row=0, column=2)
        self.relaunch = tk.BooleanVar(value=cfg.get("relaunch", False))
        tk.Checkbutton(top, text="매 사이클마다 앱 실행", variable=self.relaunch).grid(row=5, column=1, sticky="w")

        pts = tk.Frame(root)
        pts.pack(fill="x", padx=8)
        self.pbtn = {}
        for i, (key, label) in enumerate(POINTS):
            self.pbtn[key] = tk.Button(pts, command=self.safe(lambda k=key: self.pick(k)))
            self.pbtn[key].grid(row=i // 2, column=i % 2, sticky="ew")
            pts.columnconfigure(i % 2, weight=1)
        self.refresh_points()

        bar = tk.Frame(root)
        bar.pack(fill="x", padx=8, pady=4)
        tk.Button(bar, text="화면 띄우기", command=self.safe(self.mirror)).pack(side="left")
        self.start_btn = tk.Button(bar, text="시작", width=10, command=self.safe(self.start))
        self.start_btn.pack(side="left", padx=4)
        tk.Button(bar, text="정지", width=10, command=self.stop.set).pack(side="left")
        self.status = tk.Label(root, text="대기 중", anchor="w")
        self.status.pack(fill="x", padx=8)

        self.memo = tk.Text(root, wrap="none", font=("Consolas", 11), undo=True)
        self.memo.pack(fill="both", expand=True, padx=8, pady=4)
        self.memo.insert("1.0", cfg.get("memo", ""))
        self.memo.tag_config("cur", background="#3874d8", foreground="white")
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
        data.update(points=self.points, relaunch=self.relaunch.get(), memo=self.memo.get("1.0", "end-1c"))
        with open(CFG, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def close(self):
        self.stop.set()
        self.save()
        self.root.destroy()

    def refresh_points(self):
        for key, label in POINTS:
            p = self.points.get(key)
            self.pbtn[key].config(text=f"{label} {tuple(p) if p else '(미지정)'}")

    def screenshot(self):
        img = tk.PhotoImage(data=adb("exec-out", "screencap", "-p"))
        self.size = (img.width(), img.height())
        return img

    def pick(self, key):
        img = self.screenshot()
        k = max(1, -(-img.height() // (self.root.winfo_screenheight() - 120)))
        small = img.subsample(k)
        win = tk.Toplevel(self.root)
        win.title("누를 지점을 클릭하세요")
        win.geometry("+0+0")
        label = tk.Label(win, image=small, bd=0, cursor="crosshair")
        label.image = small
        label.pack()

        def clicked(e):
            self.points[key] = [e.x * k, e.y * k]
            self.refresh_points()
            self.save()
            win.destroy()
        label.bind("<Button-1>", clicked)

    def current_app(self):
        out = adb("shell", "dumpsys", "window").decode(errors="replace")
        for line in out.splitlines():
            if "mCurrentFocus" in line and "/" in line:
                self.vars["pkg"].set(line.split("/")[0].split()[-1])
                return
        raise RuntimeError("휴대폰에서 대상 앱을 연 상태로 다시 눌러주세요.")

    def mirror(self):
        subprocess.Popen([tool("scrcpy"), "--window-x=0", "--window-y=40"], creationflags=NOWIN)

    def start(self):
        if self.worker and self.worker.is_alive():
            return
        lines = self.memo.get("1.0", "end-1c").split("\n")
        lo, hi = int(self.vars["min"].get()), int(self.vars["max"].get())
        wait, first = float(self.vars["wait"].get()), int(self.vars["line"].get())
        if not 0 <= lo <= hi:
            raise ValueError("스와이프 최소/최대 값을 확인하세요.")
        if wait < 0 or first < 1:
            raise ValueError("간격과 줄 번호를 확인하세요.")
        for key, label in POINTS:
            if key not in self.points:
                raise ValueError(label + " 좌표를 먼저 지정하세요.")
        for n, text in enumerate(lines[first - 1:], first):
            if not (text.isascii() and text.isprintable()) and text.strip():
                raise ValueError(f"{n}번째 줄에 영문 외 문자나 탭이 있습니다.")
        self.screenshot()
        self.save()
        self.stop.clear()
        self.memo.config(state="disabled")
        self.start_btn.config(state="disabled")
        args = (lines, first, lo, hi, wait, self.vars["pkg"].get().strip(), self.relaunch.get(),
                dict(self.points), self.size)
        self.worker = threading.Thread(target=self.run, args=args, daemon=True)
        self.worker.start()

    def ui(self, fn):
        self.root.after(0, fn)

    def mark(self, n, message):
        self.memo.tag_remove("cur", "1.0", "end")
        self.memo.tag_add("cur", f"{n}.0", f"{n}.0 lineend+1c")
        self.memo.see(f"{n}.0")
        self.status.config(text=message)

    def pause(self, sec):
        if self.stop.wait(sec):
            raise InterruptedError

    def tap(self, p, wait):
        self.pause(0)
        adb("shell", "input", "tap", str(p[0]), str(p[1]))
        self.pause(wait)

    def launch(self, pkg, wait):
        if pkg:
            adb("shell", "monkey", "-p", quote(pkg), "-c", "android.intent.category.LAUNCHER", "1")
            self.pause(wait + 2)

    def run(self, lines, first, lo, hi, wait, pkg, relaunch, pts, size):
        w, h = size
        result = "모든 줄 완료"
        try:
            if not relaunch:
                self.launch(pkg, wait)
            for n in range(first, len(lines) + 1):
                text = lines[n - 1]
                if not text.strip():  # 빈 줄은 건너뜀
                    self.ui(lambda n=n: self.vars["line"].set(str(n + 1)))
                    continue
                self.ui(lambda n=n: self.mark(n, f"{n}번째 줄 진행 중"))
                if relaunch:
                    self.launch(pkg, wait)
                for _ in range(random.randint(lo, hi)):
                    self.pause(0)
                    adb("shell", "input", "swipe", str(w // 2), str(int(h * 0.75)),
                        str(w // 2), str(int(h * 0.25)), "300")
                    self.pause(wait)
                self.tap(pts["a"], wait)
                self.tap(pts["b"], wait)
                for part in chunks(text):
                    self.pause(0)
                    adb("shell", "input", "text", quote(part))
                self.pause(wait)
                self.tap(pts["c"], 0)
                # 확인을 누른 즉시 다음 줄로 넘겨 중복 입력을 막음
                self.ui(lambda n=n: (self.vars["line"].set(str(n + 1)), self.save()))
                self.pause(wait)
                self.tap(pts["d"], wait)
        except InterruptedError:
            result = "정지됨"
        except Exception as e:
            result = f"오류: {e}"
        self.ui(lambda: self.finish(result))

    def finish(self, message):
        self.memo.config(state="normal")
        self.start_btn.config(state="normal")
        self.status.config(text=message)
        self.save()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
