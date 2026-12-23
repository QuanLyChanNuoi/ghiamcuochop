"""Logic chọn nhiều cuộc họp trong thư viện để xóa cùng lúc.

Tách khỏi giao diện để kiểm thử không cần mở cửa sổ: giao diện chỉ
giữ một tập id đã chọn, mọi phép biến đổi (tích/bỏ tích, chọn tất cả,
lọc theo danh sách đang hiện, kế hoạch xóa) nằm ở đây.
"""
from __future__ import annotations


def prune_selection(selected, visible_ids) -> set:
    """Chỉ giữ các id còn đang hiện trong thư viện.

    Khi tìm kiếm lọc bớt danh sách hoặc cuộc họp đã bị xóa, lựa chọn
    cũ không còn nhìn thấy phải tự rơi ra để nút "Xóa đã chọn (N)"
    không đếm cả những cuộc họp người dùng không còn thấy.
    """
    visible = set(visible_ids)
    return {mid for mid in selected if mid in visible}


def toggle_selection(selected, meeting_id: str, checked: bool) -> set:
    """Tích/bỏ tích một cuộc họp, trả tập lựa chọn mới."""
    result = set(selected)
    if checked:
        result.add(meeting_id)
    else:
        result.discard(meeting_id)
    return result


def delete_plan(selected, visible_ids, current_id: str):
    """Kế hoạch xóa các cuộc họp đã chọn.

    Trả về (ids_can_xoa, xoa_cuoc_hop_dang_mo, id_mo_tiep_theo):
    - ids_can_xoa giữ đúng thứ tự đang hiện trong thư viện;
    - xoa_cuoc_hop_dang_mo cho biết cuộc họp đang mở có nằm trong
      danh sách xóa hay không;
    - id_mo_tiep_theo là cuộc họp còn lại đầu tiên trong danh sách
      để mở thay thế, hoặc None nếu không còn cuộc họp nào (giao
      diện sẽ tạo cuộc họp mới trống).
    """
    chosen = set(selected)
    ids = [mid for mid in visible_ids if mid in chosen]
    current_deleted = current_id in chosen and bool(ids)
    next_id = None
    if current_deleted:
        for mid in visible_ids:
            if mid not in chosen:
                next_id = mid
                break
    return ids, current_deleted, next_id
