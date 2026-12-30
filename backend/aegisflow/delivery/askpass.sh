#!/bin/sh
# Khớp trọn câu hỏi: máy chủ khác thì không trả lời gì.
case "$1" in
  "Username for 'https://github.com': ") printf '%s\n' 'x-access-token' ;;
  "Password for 'https://x-access-token@github.com': ")
    [ -f "${YUCREW_TOKEN_FILE:-}" ] && cat -- "$YUCREW_TOKEN_FILE" ;;
esac
exit 0
