"""Image Recognizer: find the best matching image in the img/ folder.

GUI:  python main.py
CLI:  python main.py path/to/query.jpg
"""

import os
import sys
import threading

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
IMG_DIR = os.path.join(BASE_DIR, "img")
INDEX_FILE = os.path.join(BASE_DIR, "img_index.npz")


def run_cli(query):
    from matcher import ImageMatcher

    matcher = ImageMatcher(IMG_DIR, INDEX_FILE)
    n = matcher.build_index(progress=lambda *args: print(args[-1]))
    print(f"Indexed {n} images.")
    results = matcher.search(query, k=5)
    if not results:
        print("No images found in", IMG_DIR)
        return
    print(f"\nBest match: {results[0]['path']}  ({results[0]['score']}%)\n")
    for i, r in enumerate(results, 1):
        print(f"{i}. {os.path.relpath(r['path'], BASE_DIR):50s} score={r['score']:5.1f}%  "
              f"cosine={r['similarity']:.3f}  sift_inliers={r['inliers']}")


def run_gui():
    import customtkinter as ctk
    from tkinter import filedialog
    from PIL import Image

    from matcher import ImageMatcher, IMAGE_EXTS, load_image

    ctk.set_appearance_mode("system")
    ctk.set_default_color_theme("blue")

    class App(ctk.CTk):
        def __init__(self):
            super().__init__()
            self.title("Image Recognizer")
            self.geometry("1100x720")
            self.minsize(900, 600)

            self.matcher = ImageMatcher(IMG_DIR, INDEX_FILE)
            self.ready = False
            self._images = []  # keep CTkImage references alive

            # top bar
            top = ctk.CTkFrame(self)
            top.pack(fill="x", padx=12, pady=(12, 6))
            self.select_btn = ctk.CTkButton(top, text="Select Image", command=self.select_image, state="disabled")
            self.select_btn.pack(side="left", padx=6, pady=6)
            self.rebuild_btn = ctk.CTkButton(top, text="Rebuild Index", command=lambda: self.start_indexing(True),
                                             state="disabled", fg_color="gray40")
            self.rebuild_btn.pack(side="left", padx=6, pady=6)
            self.status = ctk.CTkLabel(top, text="Loading model...", anchor="w")
            self.status.pack(side="left", padx=12, fill="x", expand=True)
            self.progress = ctk.CTkProgressBar(top, width=200)
            self.progress.set(0)
            self.progress.pack(side="right", padx=6)

            # main panels
            mid = ctk.CTkFrame(self, fg_color="transparent")
            mid.pack(fill="both", expand=True, padx=12, pady=6)
            mid.grid_columnconfigure((0, 1), weight=1, uniform="col")
            mid.grid_rowconfigure(0, weight=1)

            self.query_panel = self._panel(mid, "Query Image", 0)
            self.match_panel = self._panel(mid, "Best Match", 1)

            # other matches
            ctk.CTkLabel(self, text="Other close matches", font=ctk.CTkFont(weight="bold")).pack(anchor="w", padx=18)
            self.strip = ctk.CTkFrame(self)
            self.strip.pack(fill="x", padx=12, pady=(4, 12))
            self.thumbs = []
            for i in range(4):
                self.strip.grid_columnconfigure(i, weight=1)
                lbl = ctk.CTkLabel(self.strip, text="", compound="top")
                lbl.grid(row=0, column=i, padx=6, pady=6)
                self.thumbs.append(lbl)

            self.start_indexing(False)

        def _panel(self, parent, title, col):
            frame = ctk.CTkFrame(parent)
            frame.grid(row=0, column=col, sticky="nsew", padx=6)
            ctk.CTkLabel(frame, text=title, font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(8, 4))
            img_lbl = ctk.CTkLabel(frame, text="")
            img_lbl.pack(fill="both", expand=True, padx=8)
            info = ctk.CTkLabel(frame, text="", font=ctk.CTkFont(size=14))
            info.pack(pady=(4, 10))
            return img_lbl, info

        def _ctk_image(self, path, max_size):
            img = load_image(path)
            img.thumbnail(max_size, Image.Resampling.LANCZOS)
            cimg = ctk.CTkImage(light_image=img, dark_image=img, size=img.size)
            self._images.append(cimg)
            return cimg

        # ---- background work ----
        def set_status(self, text, frac=None):
            def apply():
                self.status.configure(text=text)
                if frac is not None:
                    self.progress.set(frac)
            self.after(0, apply)

        def start_indexing(self, force):
            self.select_btn.configure(state="disabled")
            self.rebuild_btn.configure(state="disabled")

            def work():
                try:
                    self.set_status("Loading model (first run downloads ~350 MB)...", 0)
                    self.matcher.load_model()
                    n = self.matcher.build_index(
                        progress=lambda d, t, msg: self.set_status(msg, d / t if t else 1), force=force)
                    self.set_status(f"Ready - {n} images indexed in img/", 1)
                    self.after(0, self._enable)
                except Exception as e:
                    self.set_status(f"Error: {e}")
            threading.Thread(target=work, daemon=True).start()

        def _enable(self):
            self.select_btn.configure(state="normal")
            self.rebuild_btn.configure(state="normal")

        def select_image(self):
            exts = " ".join(f"*{e}" for e in sorted(IMAGE_EXTS))
            path = filedialog.askopenfilename(title="Select an image",
                                              filetypes=[("Images", exts), ("All files", "*.*")])
            if not path:
                return
            self._images.clear()
            q_lbl, q_info = self.query_panel
            q_lbl.configure(image=self._ctk_image(path, (480, 420)))
            q_info.configure(text=os.path.basename(path))
            self.select_btn.configure(state="disabled")
            self.set_status("Searching...")

            def work():
                try:
                    results = self.matcher.search(path, k=5)
                    self.after(0, lambda: self.show_results(results))
                except Exception as e:
                    self.set_status(f"Error: {e}")
                finally:
                    self.after(0, self._enable)
            threading.Thread(target=work, daemon=True).start()

        def show_results(self, results):
            m_lbl, m_info = self.match_panel
            if not results:
                m_lbl.configure(image=None, text="No images in img/ folder")
                m_info.configure(text="")
                self.set_status("No images indexed")
                return
            best = results[0]
            m_lbl.configure(image=self._ctk_image(best["path"], (480, 420)), text="")
            m_info.configure(text=f"{os.path.basename(best['path'])}   —   {best['score']}% match")
            for lbl, r in zip(self.thumbs, results[1:] + [None] * 4):
                if r is None:
                    lbl.configure(image=None, text="")
                else:
                    lbl.configure(image=self._ctk_image(r["path"], (150, 110)),
                                  text=f"{os.path.basename(r['path'])}\n{r['score']}%")
            self.set_status(f"Best match: {os.path.basename(best['path'])} ({best['score']}%)")

    App().mainloop()


if __name__ == "__main__":
    os.makedirs(IMG_DIR, exist_ok=True)
    if len(sys.argv) > 1:
        run_cli(sys.argv[1])
    else:
        run_gui()
