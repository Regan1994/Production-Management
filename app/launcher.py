"""Windows host control window for the assembly system."""
import logging
import queue
import threading
import tkinter as tk
import webbrowser
from tkinter import messagebox
from werkzeug.serving import make_server

from app import create_app
from config import Config


def run_host_window():
    app = create_app()
    server = make_server(Config.HOST, Config.PORT, app, threaded=True)
    server_thread = threading.Thread(target=server.serve_forever, name="assembly-web-server", daemon=True)
    results = queue.Queue()

    root = tk.Tk()
    root.title("組立系統")
    root.resizable(False, False)
    root.configure(padx=24, pady=20)
    address = f"http://{Config.BROWSER_HOST}:{Config.PORT}"
    status = tk.StringVar(value=f"伺服器啟動中\n{address}")

    tk.Label(root, text="組立系統", font=("Microsoft JhengHei", 14, "bold")).pack(pady=(0, 8))
    tk.Label(root, textvariable=status, justify="center", wraplength=320,
             font=("Microsoft JhengHei", 10)).pack(pady=(0, 16))
    controls = tk.Frame(root)
    controls.pack()
    backup_button = tk.Button(controls, text="手動備份", width=12)
    backup_button.pack(side="left", padx=5)
    close_button = tk.Button(controls, text="關閉程式", width=12,
                             command=lambda: close_application())
    close_button.pack(side="left", padx=5)

    closing = False

    def finish_backup():
        try:
            outcome, detail = results.get_nowait()
        except queue.Empty:
            root.after(150, finish_backup)
            return
        backup_button.config(state="normal")
        if outcome == "ok":
            status.set(f"備份完成：{detail}")
        else:
            status.set(f"備份失敗：{detail}")
            logging.error("Manual database backup failed", exc_info=(type(detail), detail, detail.__traceback__))

    def create_backup():
        backup_button.config(state="disabled")
        status.set("正在建立手動備份…")

        def worker():
            try:
                from app.services import backup_database
                with app.app_context():
                    target = backup_database(Config.BACKUP_DIRECTORY)
                results.put(("ok", target.name))
            except Exception as exc:
                results.put(("error", exc))
        threading.Thread(target=worker, name="manual-database-backup", daemon=True).start()
        root.after(150, finish_backup)

    def close_application():
        nonlocal closing
        if closing:
            return
        if not messagebox.askyesno("關閉組立系統", "確定要停止伺服器並關閉程式？\n其他電腦將暫時無法使用系統。", parent=root):
            return
        closing = True
        status.set("正在關閉伺服器…")
        backup_button.config(state="disabled")
        close_button.config(state="disabled")

        def shutdown():
            server.shutdown()
            server.server_close()
            root.after(0, root.destroy)
        threading.Thread(target=shutdown, name="assembly-server-shutdown", daemon=True).start()

    backup_button.config(command=create_backup)
    root.protocol("WM_DELETE_WINDOW", close_application)

    server_thread.start()
    status.set(f"伺服器運行中\n{address}")
    if getattr(__import__("sys"), "frozen", False):
        root.after(900, lambda: webbrowser.open(address))
    root.mainloop()
    if server_thread.is_alive():
        server.shutdown()
        server_thread.join(timeout=10)
        server.server_close()


if __name__ == "__main__":
    run_host_window()
