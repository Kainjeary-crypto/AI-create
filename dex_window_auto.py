import ctypes, json, os, sys, threading, time
import tkinter as tk
from ctypes import wintypes as W
from tkinter import messagebox

HERE = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CFG = os.path.join(HERE, "dex_window_settings.json")
POINTS = [("id", "아이디 칸"), ("pw", "비밀번호 칸"), ("login", "로그인 버튼"),
          ("before", "스와이프 전 누를 곳"), ("swipe", "스와이프 시작점(아래쪽)"),
          ("end", "스와이프 끝점(위쪽)"), ("after", "스와이프 후 누를 곳")]

if os.name == "nt":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # 화면 배율에도 좌표가 맞도록
    except Exception:
        ctypes.windll.user32.SetProcessDPIAware()
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    u.FindWindowW.restype = u.GetForegroundWindow.restype = W.HWND
    for f in (u.IsIconic, u.SetForegroundWindow):
        f.argtypes = [W.HWND]
    u.ShowWindow.argtypes = [W.HWND, ctypes.c_int]
    u.GetClientRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
    u.ClientToScreen.argtypes = [W.HWND, ctypes.POINTER(W.POINT)]
    u.OpenClipboard.argtypes = [W.HWND]
    u.SetClipboardData.argtypes = [W.UINT, W.HANDLE]
    u.SetClipboardData.restype = k.GlobalAlloc.restype = W.HANDLE
    k.GlobalAlloc.argtypes = [W.UINT, ctypes.c_size_t]
    k.GlobalLock.argtypes = k.GlobalUnlock.argtypes = [W.HANDLE]
    k.GlobalLock.restype = ctypes.c_void_p


def split_line(line, common_pw):
    """'아이디,비번' / '아이디<탭>비번' / '아이디 비번' / '아이디'(공통 비번)"""
    line = line.strip()
    for sep in ("\t", ",", None):
        parts = line.split(sep, 1)
        if len(parts) == 2:
            return parts[0].strip(), parts[1].strip()
    return line, common_pw


def dex_window(title):
    h = u.FindWindowW(None, title)
    if not h:
        raise RuntimeError(f"'{title}' 창을 찾을 수 없습니다. DeX를 먼저 실행하세요.")
    return h


def client_area(h):
    r, p = W.RECT(), W.POINT(0, 0)
    u.GetClientRect(h, ctypes.byref(r))
    u.ClientToScreen(h, ctypes.byref(p))
    return p.x, p.y, r.right, r.bottom


def set_clipboard(text):
    data = text.encode("utf-16-le") + b"\0\0"
    for _ in range(20):
        if u.OpenClipboard(None):
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("클립보드를 열 수 없습니다.")
    try:
        u.EmptyClipboard()
        mem = k.GlobalAlloc(0x0002, len(data))
        ctypes.memmove(k.GlobalLock(mem), data, len(data))
        k.GlobalUnlock(mem)
        if not u.SetClipboardData(13, mem):
            raise RuntimeError("클립보드 복사 실패")
    finally:
        u.CloseClipboard()


def ctrl(key):
    u.keybd_event(0x11, 0, 0, 0)
    u.keybd_event(ord(key), 0, 0, 0)
    u.keybd_event(ord(key), 0, 2, 0)
    u.keybd_event(0x11, 0, 2, 0)


class App:
    def __init__(self, root):
        self.root, self.stop = root, threading.Event()
        self.worker, self.hwnd = None, None
        root.title("DeX 창 자동화")
        root.geometry("620x900")
        cfg = {}
        if os.path.exists(CFG):
            with open(CFG, encoding="utf-8") as f:
                cfg = json.load(f)
        self.points = cfg.get("points", {})
        self.logout = cfg.get("logout", [])
        self.size = cfg.get("size")

        top = tk.Frame(root)
        top.pack(fill="x", padx=8, pady=4)
        fields = [("title", "DeX 창 제목", "Samsung DeX"), ("common", "공통 비밀번호", ""),
                  ("count", "스와이프 횟수", "20"), ("gap", "스와이프 간격(초)", "1.0"),
                  ("wait", "클릭 후 대기(초)", "1.5"), ("load", "로그인 후 대기(초)", "5"),
                  ("line", "다음에 쓸 줄", "1")]
        self.vars = {}
        for i, (key, label, default) in enumerate(fields):
            tk.Label(top, text=label).grid(row=i, column=0, sticky="w")
            self.vars[key] = tk.StringVar(value=cfg.get(key, default))
            tk.Entry(top, textvariable=self.vars[key], width=28,
                     show="*" if key == "common" else "").grid(row=i, column=1, sticky="w")
        self.wheel = tk.BooleanVar(value=cfg.get("wheel", False))
        tk.Checkbutton(top, text="드래그 대신 마우스 휠로 스크롤", variable=self.wheel).grid(
            row=len(fields), column=1, sticky="w")

        tk.Label(root, text="버튼을 누른 뒤 3초 안에 DeX 화면의 해당 위치에 마우스를 올려두세요.").pack()
        pts = tk.Frame(root)
        pts.pack(fill="x", padx=8)
        self.pbtn = {}
        for i, (key, label) in enumerate(POINTS):
            self.pbtn[key] = tk.Button(pts, command=lambda key=key: self.pick(key))
            self.pbtn[key].grid(row=i // 2, column=i % 2, sticky="ew")
            pts.columnconfigure(i % 2, weight=1)
        out = tk.Frame(root)
        out.pack(fill="x", padx=8, pady=4)
        tk.Button(out, text="로그아웃 클릭 추가", command=lambda: self.pick(None)).pack(side="left")
        tk.Button(out, text="로그아웃 클릭 지우기", command=self.clear_logout).pack(side="left", padx=4)
        self.out_label = tk.Label(out)
        self.out_label.pack(side="left")

        bar = tk.Frame(root)
        bar.pack(fill="x", padx=8, pady=4)
        self.start_btn = tk.Button(bar, text="시작", width=10, command=self.start)
        self.start_btn.pack(side="left")
        tk.Button(bar, text="정지 (F8)", width=10, command=self.stop.set).pack(side="left", padx=4)
        self.status = tk.Label(root, text="대기 중", anchor="w")
        self.status.pack(fill="x", padx=8)
        tk.Label(root, text="메모장: 한 줄에 '아이디,비밀번호' (아이디만 쓰면 공통 비밀번호)").pack()
        self.memo = tk.Text(root, wrap="none", font=("Consolas", 11), undo=True)
        self.memo.pack(fill="both", expand=True, padx=8, pady=4)
        self.memo.insert("1.0", cfg.get("memo", ""))
        self.memo.tag_config("cur", background="#3874d8", foreground="white")
        self.refresh()
        root.protocol("WM_DELETE_WINDOW", self.close)

    def save(self):
        data = {key: v.get() for key, v in self.vars.items()}
        data.update(points=self.points, logout=self.logout, size=self.size,
                    wheel=self.wheel.get(), memo=self.memo.get("1.0", "end-1c"))
        with open(CFG, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def close(self):
        self.stop.set()
        self.save()
        self.root.destroy()

    def refresh(self):
        for key, label in POINTS:
            self.pbtn[key].config(text=f"{label} {'✔' if key in self.points else '(미지정)'}")
        self.out_label.config(text=f"{len(self.logout)}개 지정됨")

    def clear_logout(self):
        self.logout = []
        self.refresh()
        self.save()

    def pick(self, key, left=3):
        if self.worker and self.worker.is_alive():
            return
        if left:
            self.status.config(text=f"{left}초 뒤 마우스 위치를 저장합니다")
            self.root.after(1000, lambda: self.pick(key, left - 1))
            return
        try:
            x0, y0, w, h = client_area(dex_window(self.vars["title"].get()))
            p = W.POINT()
            u.GetCursorPos(ctypes.byref(p))
            x, y = p.x - x0, p.y - y0
            if not (0 <= x < w and 0 <= y < h):
                raise RuntimeError("마우스가 DeX 창 밖에 있습니다.")
            if self.size != [w, h]:  # 창 크기가 바뀌면 좌표를 처음부터 다시 지정
                self.points, self.logout, self.size = {}, [], [w, h]
            if key:
                self.points[key] = [x, y]
            else:
                self.logout.append([x, y])
            self.status.config(text="저장했습니다")
            self.refresh()
            self.save()
        except Exception as e:
            messagebox.showerror("오류", str(e))

    def start(self):
        if self.worker and self.worker.is_alive():
            return
        try:
            v = {key: var.get() for key, var in self.vars.items()}
            count, first = int(v["count"]), int(v["line"])
            gap, wait, load = float(v["gap"]), float(v["wait"]), float(v["load"])
            if count < 0 or first < 1 or min(gap, wait, load) < 0:
                raise ValueError("숫자 설정을 확인하세요.")
            if any(key not in self.points for key, _ in POINTS) or not self.logout:
                raise ValueError("모든 좌표와 로그아웃 클릭을 지정하세요.")
            lines = self.memo.get("1.0", "end-1c").split("\n")
            jobs = []
            for n, line in enumerate(lines[first - 1:], first):
                if not line.strip():
                    continue
                user, pw = split_line(line, v["common"])
                if not user or not pw:
                    raise ValueError(f"{n}번째 줄의 아이디/비밀번호를 확인하세요.")
                jobs.append((n, user, pw))
            if not jobs:
                raise ValueError("처리할 줄이 없습니다.")
            self.hwnd = dex_window(v["title"])
            if list(client_area(self.hwnd)[2:]) != self.size:
                raise ValueError("DeX 창 크기가 바뀌었습니다. 좌표를 다시 지정하세요.")
        except Exception as e:
            messagebox.showerror("오류", str(e))
            return
        self.save()
        self.stop.clear()
        self.memo.config(state="disabled")
        self.start_btn.config(state="disabled")
        if u.IsIconic(self.hwnd):
            u.ShowWindow(self.hwnd, 9)
        u.SetForegroundWindow(self.hwnd)
        args = (jobs, count, gap, wait, load, self.wheel.get(), dict(self.points), list(self.logout))
        self.worker = threading.Thread(target=self.run, args=args, daemon=True)
        self.worker.start()

    def check(self, sec=0):
        end = time.time() + sec
        while True:
            if self.stop.is_set() or u.GetAsyncKeyState(0x77) & 0x8000:
                raise InterruptedError("정지됨")
            if u.GetForegroundWindow() != self.hwnd:  # 다른 창에 비밀번호가 입력되지 않도록
                raise InterruptedError("DeX 창이 앞에 있지 않아 정지했습니다")
            if time.time() >= end:
                return
            time.sleep(0.05)

    def move(self, p):
        self.check()
        x0, y0 = client_area(self.hwnd)[:2]
        u.SetCursorPos(x0 + p[0], y0 + p[1])
        u.mouse_event(0x0001, 0, 0, 0, 0)
        time.sleep(0.05)

    def click(self, p, wait):
        self.move(p)
        u.mouse_event(0x0002, 0, 0, 0, 0)
        time.sleep(0.08)
        u.mouse_event(0x0004, 0, 0, 0, 0)
        self.check(wait)

    def paste(self, p, text, wait):
        self.click(p, wait)
        set_clipboard(text)
        self.check(wait)  # PC 클립보드가 DeX로 넘어갈 시간
        ctrl("A")
        ctrl("V")
        self.check(wait)

    def swipe(self, a, b, wheel):
        self.move(a)
        if wheel:
            for _ in range(5):
                u.mouse_event(0x0800, 0, 0, ctypes.c_ulong(-120 & 0xFFFFFFFF), 0)
                self.check(0.05)
            return
        u.mouse_event(0x0002, 0, 0, 0, 0)
        try:
            for i in range(1, 21):
                self.move([a[0] + (b[0] - a[0]) * i // 20, a[1] + (b[1] - a[1]) * i // 20])
        finally:
            u.mouse_event(0x0004, 0, 0, 0, 0)

    def ui(self, fn):
        self.root.after(0, fn)

    def mark(self, n):
        self.memo.tag_remove("cur", "1.0", "end")
        self.memo.tag_add("cur", f"{n}.0", f"{n}.0 lineend+1c")
        self.memo.see(f"{n}.0")
        self.status.config(text=f"{n}번째 줄 진행 중")

    def done(self, n):
        self.vars["line"].set(str(n + 1))
        self.save()

    def run(self, jobs, count, gap, wait, load, wheel, pts, logout):
        result = "모든 줄 완료"
        try:
            self.check(wait)
            for n, user, pw in jobs:
                self.ui(lambda n=n: self.mark(n))
                self.paste(pts["id"], user, wait)
                self.paste(pts["pw"], pw, wait)
                self.click(pts["login"], load)
                self.click(pts["before"], wait)
                for _ in range(count):
                    self.swipe(pts["swipe"], pts["end"], wheel)
                    self.check(gap)
                self.click(pts["after"], wait)
                for p in logout:
                    self.click(p, wait)
                self.ui(lambda n=n: self.done(n))  # 로그아웃까지 끝나야 다음 줄
        except Exception as e:
            result = str(e)
        finally:
            try:
                set_clipboard("")
            except Exception:
                pass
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
