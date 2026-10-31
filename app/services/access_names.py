"""Conservative IC access-name normalization; independent of tariff aliases."""
import re
import unicodedata


def display_name(name):
    value = unicodedata.normalize("NFKC",name).strip()
    # Direction labels belong to endpoints, not to distinct IC tariff names.
    value = re.sub(r"\s*\((?:上り|下り|内回り|外回り|上り線|下り線)\)\s*$","",value)
    value = re.sub(r"(?:インターチェンジ|出入口|入口|出口|IC)$","",value,flags=re.I).strip()
    return value


def access_key(name):
    return "".join(display_name(name).casefold().split())
