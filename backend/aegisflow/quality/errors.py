"""Lỗi báo cáo không mang nội dung đầu vào."""


class ReportRejected(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)
