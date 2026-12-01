"""인증 신호.

`password_changed` — 비밀번호가 바뀌었다(재설정·변경). 인자 `user`.
인가 서버가 리프레시 패밀리를 폐기한다.
"""

from django.dispatch import Signal

password_changed = Signal()
