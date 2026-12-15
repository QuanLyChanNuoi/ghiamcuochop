"""Điểm khởi chạy Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi.

Giữ nguyên tên file cũ để bộ cài đặt Windows, quy trình đóng gói
PyInstaller và tính năng tự cập nhật hoạt động như trước.
"""
import tkinter as tk
from tkinter import messagebox


def main() -> None:
    try:
        from bienbanhop.ui import main as run_app
    except ImportError as exc:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror(
            "Thiếu thư viện",
            "Ứng dụng thiếu thư viện cần thiết:\n"
            f"{exc}\n\nHãy cài bản mới nhất từ GitHub Releases hoặc chạy:\n"
            "python -m pip install -r requirements.txt",
        )
        root.destroy()
        return
    run_app()


if __name__ == "__main__":
    main()
