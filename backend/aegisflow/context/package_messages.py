"""Lời giải thích cố định cho lỗi khai báo gói."""

MESSAGES = {
    "package_undeclared": (
        "Remove the package, or use one already in the project, known to the Library, "
        "or declared in the approved plan. You cannot declare a new package after approval. "
        "Gỡ gói, hoặc dùng gói đã có trong project, Library đã biết hoặc đã khai trong plan được duyệt. "
        "Không thể khai thêm gói sau khi duyệt."
    ),
    "manifest_invalid": (
        "The manifest cannot be read. Fix the named file and submit again. "
        "Manifest không đọc được. Sửa file được nêu rồi nộp lại."
    ),
    "manifest_limit": (
        "Manifest reading exceeded its limit. Reduce the number or size of manifests. "
        "Việc đọc manifest vượt giới hạn. Giảm số lượng hoặc kích thước manifest."
    ),
    "package_known": (
        "This package is already known to the Library. Remove it from outside_library. "
        "Library đã biết gói này. Gỡ gói khỏi danh sách bên ngoài."
    ),
    "package_existing": (
        "This package is already in the project. Remove it from outside_library. "
        "Gói này đã có trong project. Gỡ gói khỏi danh sách bên ngoài."
    ),
    "package_duplicate": (
        "This package is listed more than once. Remove the duplicate. "
        "Gói này được liệt kê nhiều lần. Gỡ mục trùng."
    ),
}
