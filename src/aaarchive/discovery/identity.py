"""候補URLを保存・取得状態更新で共通のthread identityへそろえる。"""

from aaarchive.parsing.adapters.shitaraba import thread_identity_from_url
from aaarchive.parsing.models import ThreadIdentity
from aaarchive.urls import normalize_http_url


def normalize_candidate_url(value: str) -> tuple[str, ThreadIdentity | None]:
    normalized = normalize_http_url(value)
    identity = thread_identity_from_url(normalized)
    return (identity.canonical_url if identity is not None else normalized, identity)
