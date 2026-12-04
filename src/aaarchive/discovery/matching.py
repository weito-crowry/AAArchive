"""決定的な投稿照合と、機械候補の証拠構築。"""

import unicodedata
from dataclasses import dataclass

from aaarchive.discovery.models import (
    ListedPostInput,
    MatchCandidateInput,
    OriginalPostInput,
)

MATCH_RULES_REVISION = "i3-match-3"
_MIN_INFORMATIVE_BODY_CHARS = 24


@dataclass(frozen=True, slots=True)
class _BodyFacts:
    normalized: str | None
    informative: bool


def match_posts(
    listed_posts: tuple[ListedPostInput, ...],
    original_posts: tuple[OriginalPostInput, ...],
) -> tuple[tuple[MatchCandidateInput, ...], dict[str, object]]:
    """1記事と複数thread parseを比較し、投稿別の候補と集計を返す。"""
    grouped: dict[tuple[object, ...], list[OriginalPostInput]] = {}
    for original in original_posts:
        grouped.setdefault(_post_group_key(original), []).append(original)
    ordered_groups = tuple(grouped.items())
    group_positions = {key: index for index, (key, _) in enumerate(ordered_groups)}
    number_index: dict[int, set[int]] = {}
    body_index: dict[str, set[int]] = {}
    datetime_trip_index: dict[tuple[str, str], set[int]] = {}
    datetime_uid_index: dict[tuple[str, str], set[int]] = {}
    original_body_facts: dict[int, _BodyFacts] = {}

    for original in original_posts:
        group_position = group_positions[_post_group_key(original)]
        original_body_facts[id(original)] = _body_facts(original.body, original.body_state)
        if original.number is not None:
            number_index.setdefault(original.number, set()).add(group_position)
        if _body_available(original.body, original.body_state):
            body_index.setdefault(original.body, set()).add(group_position)
            normalized = original_body_facts[id(original)].normalized
            if normalized is not None:
                body_index.setdefault(normalized, set()).add(group_position)
        if original.datetime_raw:
            if original.trip:
                datetime_trip_index.setdefault((original.datetime_raw, original.trip), set()).add(
                    group_position
                )
            if original.uid:
                datetime_uid_index.setdefault((original.datetime_raw, original.uid), set()).add(
                    group_position
                )

    outputs: list[MatchCandidateInput] = []
    counts = {"matched": 0, "ambiguous": 0, "unmatched": 0, "conflict": 0}
    candidate_group_total = 0
    for listed in listed_posts:
        listed_facts = _body_facts(listed.body, listed.body_state)
        candidate_positions: set[int] = set()
        if listed.number is not None:
            candidate_positions.update(number_index.get(listed.number, ()))
        if _body_available(listed.body, listed.body_state):
            candidate_positions.update(body_index.get(listed.body, ()))
            if listed_facts.normalized is not None:
                candidate_positions.update(body_index.get(listed_facts.normalized, ()))
        if listed.datetime_raw:
            if listed.trip:
                candidate_positions.update(
                    datetime_trip_index.get((listed.datetime_raw, listed.trip), ())
                )
            if listed.uid:
                candidate_positions.update(
                    datetime_uid_index.get((listed.datetime_raw, listed.uid), ())
                )
        matches: list[
            tuple[tuple[object, ...], list[OriginalPostInput], list[dict[str, object]]]
        ] = []
        for group_position in sorted(candidate_positions):
            key, observations = ordered_groups[group_position]
            evidence_by_observation = [
                _compare(
                    listed,
                    observation,
                    listed_facts,
                    original_body_facts[id(observation)],
                )
                for observation in observations
            ]
            if any(_has_evidence(evidence) for evidence in evidence_by_observation):
                matches.append((key, observations, evidence_by_observation))
        if not matches:
            counts["unmatched"] += 1
            outputs.append(
                MatchCandidateInput(
                    listed.id,
                    None,
                    "unmatched",
                    {
                        "listed_number": listed.number,
                        "listed_body_state": listed.body_state,
                        "candidate_count": 0,
                        "observation_ids": [],
                    },
                )
            )
            continue
        candidate_group_total += len(matches)

        qualified = [
            index
            for index, (_, _, evidence_rows) in enumerate(matches)
            if any(_qualifies(evidence) for evidence in evidence_rows)
        ]
        statuses: list[str] = []
        for _, _, evidence_rows in matches:
            if any(_has_conflict(evidence) for evidence in evidence_rows) and not any(
                _qualifies(evidence) and not _has_conflict(evidence) for evidence in evidence_rows
            ):
                statuses.append("conflict")
            else:
                statuses.append("ambiguous")
        if len(qualified) == 1:
            statuses[qualified[0]] = "matched"
        elif len(qualified) > 1:
            for index in qualified:
                statuses[index] = "ambiguous"

        if "matched" in statuses:
            counts["matched"] += 1
        elif "ambiguous" in statuses:
            counts["ambiguous"] += 1
        elif "conflict" in statuses:
            counts["conflict"] += 1
        else:
            counts["unmatched"] += 1

        for (_, observations, evidence_rows), status in zip(matches, statuses, strict=True):
            ranked = sorted(
                zip(observations, evidence_rows, strict=True),
                key=lambda pair: _observation_rank(pair[0], pair[1]),
                reverse=True,
            )
            representative = ranked[0][0]
            evidence = dict(ranked[0][1])
            evidence["candidate_count"] = len(matches)
            evidence["observation_ids"] = sorted({item.id for item in observations})
            evidence["parse_ids"] = sorted({item.parse_id for item in observations})
            evidence["observation_evidence"] = [
                {
                    "observation_id": item.id,
                    "parse_id": item.parse_id,
                    "ordinal": item.ordinal,
                    "parse_page_offset": max(item.ordinal - 1, 0),
                    "conflicts": compared["conflicts"],
                    "body_state": compared["original_body_state"],
                }
                for item, compared in ranked
            ]
            outputs.append(
                MatchCandidateInput(
                    listed.id,
                    representative.id,
                    status,
                    evidence,
                )
            )
    summary: dict[str, object] = {
        "listed_post_count": len(listed_posts),
        "candidate_group_count": candidate_group_total,
        **counts,
        "rules_revision": MATCH_RULES_REVISION,
    }
    return tuple(outputs), summary


def _post_group_key(post: OriginalPostInput) -> tuple[object, ...]:
    thread: tuple[object, ...] = (post.provider, post.board_key, post.thread_key)
    if post.thread_key is None:
        thread = ("thread_id", post.thread_id, post.parse_id)
    if post.post_id is not None:
        identity: tuple[object, ...] = ("post_id", post.post_id)
    elif post.number is not None:
        identity = ("number", post.number)
    else:
        identity = ("observation", post.id)
    return (*thread, *identity)


def _compare(
    listed: ListedPostInput,
    original: OriginalPostInput,
    listed_body_facts: _BodyFacts | None = None,
    original_body_facts: _BodyFacts | None = None,
) -> dict[str, object]:
    number_match = listed.number is not None and listed.number == original.number
    trip_match = _same_nonempty(listed.trip, original.trip)
    uid_match = _same_nonempty(listed.uid, original.uid)
    datetime_match = _same_nonempty(listed.datetime_raw, original.datetime_raw)
    body_available = _body_available(listed.body, listed.body_state) and _body_available(
        original.body, original.body_state
    )
    listed_body_facts = listed_body_facts or _body_facts(listed.body, listed.body_state)
    original_body_facts = original_body_facts or _body_facts(original.body, original.body_state)
    body_exact = body_available and listed.body == original.body
    body_normalized = (
        body_available
        and not body_exact
        and listed_body_facts.normalized == original_body_facts.normalized
    )
    conflicts: list[str] = []
    if (
        listed.number is not None
        and original.number is not None
        and listed.number != original.number
    ):
        conflicts.append("number")
    for label, left, right in (
        ("trip", listed.trip, original.trip),
        ("uid", listed.uid, original.uid),
        ("datetime", listed.datetime_raw, original.datetime_raw),
    ):
        if left is not None and right is not None and left != right:
            conflicts.append(label)
    return {
        "listed_ordinal": listed.ordinal,
        "listed_page_offset": max(listed.ordinal - 1, 0),
        "listed_number": listed.number,
        "original_ordinal": original.ordinal,
        "original_page_offset": max(original.ordinal - 1, 0),
        "original_number": original.number,
        "number_match": number_match,
        "trip_match": trip_match,
        "uid_match": uid_match,
        "datetime_match": datetime_match,
        "body_exact": body_exact,
        "body_normalized": body_normalized,
        "body_informative": listed_body_facts.informative,
        "listed_body_state": listed.body_state,
        "original_body_state": original.body_state,
        "conflicts": conflicts,
        "thread_identity": {
            "provider": original.provider,
            "board_key": original.board_key,
            "thread_key": original.thread_key,
        },
    }


def _has_evidence(evidence: dict[str, object]) -> bool:
    if any(evidence[key] is True for key in ("number_match", "body_exact", "body_normalized")):
        return True
    return evidence["datetime_match"] is True and any(
        evidence[key] is True for key in ("trip_match", "uid_match")
    )


def _has_conflict(evidence: dict[str, object]) -> bool:
    return bool(evidence["conflicts"])


def _qualifies(evidence: dict[str, object]) -> bool:
    if _has_conflict(evidence):
        return False
    body_plus_metadata = (
        evidence["body_exact"] is True
        and evidence["body_informative"] is True
        and any(
            evidence[key] is True
            for key in ("number_match", "trip_match", "uid_match", "datetime_match")
        )
    )
    metadata_pair = (
        evidence["number_match"] is True
        and (evidence["uid_match"] is True or evidence["datetime_match"] is True)
    ) or (evidence["uid_match"] is True and evidence["datetime_match"] is True)
    return body_plus_metadata or metadata_pair


def _observation_rank(
    observation: OriginalPostInput, evidence: dict[str, object]
) -> tuple[int, int, int, int, int]:
    evidence_weight = sum(
        evidence[key] is True
        for key in ("body_exact", "number_match", "uid_match", "datetime_match", "trip_match")
    )
    return (
        int(not _has_conflict(evidence)),
        int(_qualifies(evidence)),
        evidence_weight,
        observation.parse_id,
        observation.id,
    )


def _normalize_body(body: str) -> str:
    return unicodedata.normalize("NFC", body.replace("\r\n", "\n").replace("\r", "\n"))


def _body_available(body: str, body_state: str) -> bool:
    return body_state not in {"empty", "missing", "deleted"} and body != ""


def _body_facts(body: str, body_state: str) -> _BodyFacts:
    normalized = _normalize_body(body) if _body_available(body, body_state) else None
    informative_count = sum(not character.isspace() for character in body)
    return _BodyFacts(normalized, informative_count >= _MIN_INFORMATIVE_BODY_CHARS)


def _same_nonempty(left: str | None, right: str | None) -> bool:
    return left is not None and right is not None and left != "" and left == right
