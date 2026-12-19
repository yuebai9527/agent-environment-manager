"""Image controls in the native WT composer. Text stays editable as sent."""

from pathlib import Path
import tkinter as tk

from wt_images import image_refs, render_image, reveal_image


class AttachmentStrip:
    def __init__(self, editor, parent):
        self.editor = editor
        self.bar = tk.Frame(parent, bg=parent.cget("bg"))
        self.paths = []
        self.offset = 0
        self.viewer = self.timer = None
        self.cache = {}
        self.page_size = 4
        parent.bind("<Configure>", self.reflow, add="+")

    def reflow(self, event):
        size = max(2, (event.width - 56) // 76)
        if size != self.page_size:
            self.page_size = size
            if self.paths:
                self.draw()

    def schedule(self):
        if self.timer:
            self.bar.after_cancel(self.timer)
        self.timer = self.bar.after(120, self.refresh)

    def clear(self):
        if self.timer:
            self.bar.after_cancel(self.timer)
            self.timer = None
        self.close_viewer()
        self.bar.pack_forget()
        for child in self.bar.winfo_children():
            child.destroy()
        self.paths.clear()
        self.cache.clear()
        self.offset = 0

    def refresh(self):
        self.timer = None
        if not self.editor.target:
            return
        body = self.editor.text.get("1.0", "end-1c")
        paths = list(dict.fromkeys(path for _, _, path in image_refs(body)))
        if self.paths == paths:
            return
        for path in paths:
            if path not in self.cache:
                try:
                    self.cache[path] = tk.PhotoImage(data=render_image(path, 70, 52))
                except (tk.TclError, OSError, ValueError):
                    continue
        self.paths = [path for path in paths if path in self.cache]
        self.offset = max(0, len(self.paths) - self.page_size)
        self.draw()
        self.editor.resize()

    def draw(self):
        for child in self.bar.winfo_children():
            child.destroy()
        if not self.paths:
            self.bar.pack_forget()
            return
        self.bar.pack(fill="x", before=self.editor.text, pady=(5, 0))
        bg = self.bar.cget("bg")
        controls = dict(relief="flat", cursor="hand2", bg=bg, fg="#103f93", activebackground="#eaf4ff")
        multi = len(self.paths) > self.page_size
        self.offset = min(self.offset, max(0, len(self.paths) - self.page_size))
        if multi:
            for step, symbol, side in ((-1, "‹", "left"), (1, "›", "right")):
                tk.Button(self.bar, text=symbol, width=1, **controls,
                          command=lambda s=step: self.page(s)).pack(side=side)
        for path in self.paths[self.offset:self.offset + self.page_size]:
            button = tk.Button(self.bar, image=self.cache[path], width=70, height=52, **controls,
                               command=lambda p=path: self.preview(p))
            button.pack(side="left", padx=1)
            button.bind("<Button-3>", lambda _, p=path: self.reveal(p))

    def page(self, step):
        self.offset = (self.offset + step * self.page_size)
        if self.offset >= len(self.paths):
            self.offset = 0
        elif self.offset < 0:
            self.offset = len(self.paths) - self.page_size
        self.draw()

    def reveal(self, path):
        try:
            reveal_image(path)
        except OSError:
            label = "Image unavailable" if self.editor.target["english"] else "图片已移动或无法访问"
            if self.viewer:
                self.viewer.title(label)
            else:
                self.editor.hint.configure(text=label)

    def close_viewer(self):
        if self.viewer:
            self.viewer.destroy()
            self.viewer = None
            self.editor.pointer = self.editor.root.winfo_pointerxy()
            self.editor.text.focus_force()

    def preview(self, path):
        self.editor.on_enter(None)
        if self.viewer:
            self.close_viewer()
        view = self.viewer = tk.Toplevel(self.editor.root)
        view.attributes("-topmost", True)
        view.configure(bg="#142b47")
        w, h = min(1000, view.winfo_screenwidth() - 80), min(720, view.winfo_screenheight() - 100)
        view.geometry(f"{w}x{h}")
        view.protocol("WM_DELETE_WINDOW", self.close_viewer)
        view.bind("<Escape>", lambda _: self.close_viewer())
        toolbar = tk.Frame(view, bg="#e4edfc")
        toolbar.pack(fill="x")
        canvas = tk.Canvas(view, bg="#142b47", highlightthickness=0, cursor="fleur")
        canvas.pack(fill="both", expand=True)
        index = self.paths.index(path)
        zoom = 1
        english = self.editor.target["english"]

        def show(step=0, factor=1):
            nonlocal index, zoom
            index = (index + step) % len(self.paths)
            zoom = 1 if step or not factor else max(.25, min(4, zoom * factor))
            current = self.paths[index]
            view.title(f"{index + 1} / {len(self.paths)}    {Path(current).name}")
            try:
                data = render_image(current, int(w * zoom), int((h - 46) * zoom))
                canvas.photo = tk.PhotoImage(data=data)
            except (OSError, tk.TclError):
                canvas.photo = self.cache[current]
            canvas.delete("all")
            canvas.create_image(w // 2, (h - 46) // 2, image=canvas.photo)
            canvas.xview_moveto(0)
            canvas.yview_moveto(0)

        for label, command in (("‹", lambda: show(-1)), ("›", lambda: show(1)),
                               ("−", lambda: show(factor=.8)), ("+", lambda: show(factor=1.25)),
                               ("Fit" if english else "适应窗口", lambda: show(factor=0)),
                               ("Show in Explorer" if english else "在文件夹中显示", lambda: self.reveal(self.paths[index])),
                               ("Close" if english else "关闭", self.close_viewer)):
            tk.Button(toolbar, text=label, relief="flat", foreground="#123865", background="#e4edfc",
                      cursor="hand2", padx=12, command=command).pack(side="left", pady=3)
        view.bind("<Left>", lambda _: show(-1))
        view.bind("<Right>", lambda _: show(1))
        canvas.bind("<MouseWheel>", lambda e: show(factor=1.25 if e.delta > 0 else .8))
        canvas.bind("<ButtonPress-1>", lambda e: canvas.scan_mark(e.x, e.y))
        canvas.bind("<B1-Motion>", lambda e: canvas.scan_dragto(e.x, e.y, gain=1))
        show()
        view.focus_force()
