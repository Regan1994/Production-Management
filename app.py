import sys
import threading
import time
import webbrowser

from app import create_app
from config import Config


if __name__ == "__main__":
    if getattr(sys, "frozen", False):
        from app.launcher import run_host_window
        try:
            run_host_window()
        except Exception as exc:
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("組立系統啟動失敗", str(exc), parent=root)
            root.destroy()
    else:
        app = create_app()
        app.run(host=Config.HOST, port=Config.PORT, debug=False, use_reloader=False)
