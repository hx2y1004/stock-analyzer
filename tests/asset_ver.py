"""정적 파일 캐시 번호 읽기 (시험 공용). 번호는 올라가기만 하므로 시험은 '이 번호 이상'인지만 본다."""
import re


def ver(src, name):
    """화면 소스의 `name?v=숫자` → 숫자. 없으면 -1 (비교가 실패한다)."""
    m = re.search(r"(?<![\w.-])" + re.escape(name) + r"\?v=(\d+)", src)
    return int(m.group(1)) if m else -1


def sw_ver(src):
    """서비스 워커 소스의 CACHE_VERSION 숫자. 없으면 -1."""
    m = re.search(r"CACHE_VERSION = 'sa-v(\d+)'", src)
    return int(m.group(1)) if m else -1
