"""Offline direct win rates grouped by a separately confirmed task taxonomy."""

from __future__ import annotations

from collections.abc import Iterable
from fractions import Fraction
import hashlib
import json
from pathlib import Path
from typing import Any

from build_leaderboard import normalized_row


OUTCOMES = ("A比B好", "B比A好", "A和B都好", "A和B都不好")
SOURCES = ("judge", "failure_routing", "human")
CLASSIFICATION_FIELDS = {"classification", "classification_version"}


def _source(path: Path) -> dict[str, str]:
    return {"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _read_tasks(path: Path) -> dict[str, dict[str, Any]]:
    tasks = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            task = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"invalid task JSON: {path}:{number}") from exc
        if not isinstance(task, dict) or not isinstance(task.get("task_id"), str) or not task["task_id"].strip():
            raise ValueError(f"missing task_id: {path}:{number}")
        task_id = task["task_id"]
        if task_id in tasks:
            raise ValueError(f"duplicate task_id: {task_id}")
        tasks[task_id] = task
    if not tasks:
        raise ValueError(f"empty task catalog: {path}")
    return tasks


def _catalogs(tasks_path: Path, classification_path: Path, taxonomy_path: Path) -> tuple[dict, list, dict]:
    original, classified = _read_tasks(tasks_path), _read_tasks(classification_path)
    taxonomy = json.loads(taxonomy_path.read_text(encoding="utf-8"))
    if not isinstance(taxonomy, list) or not taxonomy:
        raise ValueError("taxonomy must be a nonempty list")
    by_code, by_label = {}, set()
    for category in taxonomy:
        if not isinstance(category, dict) or any(
            not isinstance(category.get(key), str) or not category[key].strip()
            for key in ("code", "scenario_domain", "task_direction")
        ):
            raise ValueError("taxonomy category requires code, scenario_domain and task_direction")
        code = category["code"]
        label = (category["scenario_domain"], category["task_direction"])
        if code in by_code or label in by_label:
            raise ValueError("duplicate taxonomy code or domain/direction")
        by_code[code] = category
        by_label.add(label)
    versions = set()
    for task_id, task in classified.items():
        if task_id not in original:
            raise ValueError(f"classified task missing from original catalog: {task_id}")
        def content(item):
            return json.dumps({key: value for key, value in item.items() if key not in CLASSIFICATION_FIELDS},
                              sort_keys=True, ensure_ascii=False, allow_nan=False)
        if content(task) != content(original[task_id]):
            raise ValueError(f"task content changed beyond classification: {task_id}")
        version = task.get("classification_version")
        if not isinstance(version, str) or not version.strip():
            raise ValueError(f"missing classification_version: {task_id}")
        versions.add(version)
        label = task.get("classification")
        if not isinstance(label, dict) or label.get("task_id") != task_id:
            raise ValueError(f"missing or mismatched classification task_id: {task_id}")
        category = by_code.get(label.get("primary_code"))
        if category is None:
            raise ValueError(f"unknown classification code: {task_id}")
        if any(label.get(key) != category[key] for key in ("scenario_domain", "task_direction")):
            raise ValueError(f"classification does not match taxonomy: {task_id}")
    if len(versions) != 1:
        raise ValueError("mixed classification versions")
    version = next(iter(versions))
    provenance = {
        "classification_version": version,
        "tasks_source": {**_source(tasks_path), "task_count": len(original)},
        "classification_source": {**_source(classification_path), "task_count": len(classified)},
        "taxonomy_source": {**_source(taxonomy_path), "category_count": len(taxonomy)},
        "excluded_task_ids": sorted(set(original) - set(classified)),
        "original_task_fields_unchanged": True,
        "classification_records": [
            {"task_id": task_id, "classification_version": version,
             "classification": task["classification"]}
            for task_id, task in sorted(classified.items())
        ],
        "confirmation_sources": [],
    }
    for name in ("approval.json", "tasks_export_manifest.json"):
        path = classification_path.with_name(name)
        if not path.exists():
            continue
        document = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ValueError(f"invalid classification provenance: {name}")
        if name == "tasks_export_manifest.json":
            if document.get("classification_version", version) != version:
                raise ValueError("classification manifest version mismatch")
            expected_source = document.get("source_tasks_sha256")
            if expected_source and expected_source != provenance["tasks_source"]["sha256"]:
                raise ValueError("classification manifest original task hash mismatch")
            output = document.get("outputs", {}).get(classification_path.name, {})
            if output.get("sha256") and output["sha256"] != provenance["classification_source"]["sha256"]:
                raise ValueError("classification manifest output hash mismatch")
        provenance["confirmation_sources"].append({**_source(path), "document": document})
    return classified, taxonomy, provenance


def _model_names(models: Iterable[str | dict[str, Any]]) -> tuple[list[str], dict[str, bool]]:
    names, flags = [], {}
    for model in models:
        name = model.get("model") if isinstance(model, dict) else model
        if not isinstance(name, str) or not name.strip() or name in flags:
            raise ValueError("model roster contains a missing or duplicate model")
        names.append(name)
        flags[name] = bool(model.get("is_new", False)) if isinstance(model, dict) else False
    if not names:
        raise ValueError("model roster is empty")
    return names, flags


def _source_counts(battles: Iterable[dict[str, Any]]) -> dict[str, int]:
    """Count every supported decision source, retaining the old machine shape.

    Machine-only dimension payloads historically exposed only ``judge`` and
    ``failure_routing``.  Keep that JSON shape when no human records are
    present, while adding ``human`` whenever human annotations are included.
    This keeps existing consumers compatible and makes the human count
    available to the human leaderboard and its evidence view.
    """
    counts = {source: 0 for source in SOURCES}
    for battle in battles:
        source = battle["decided_by"]
        if source not in counts:
            raise ValueError(f"unsupported decision source: {source}")
        counts[source] += 1
    if not counts["human"]:
        counts.pop("human")
    return counts


def _rows(battles: list[dict], names: list[str], flags: dict[str, bool]) -> list[dict]:
    rows = []
    for name in names:
        selected = [battle for battle in battles if name in (battle["model_a"], battle["model_b"])]
        counts = [0, 0, 0, 0]
        for battle in selected:
            outcome = OUTCOMES.index(battle["outcome"])
            if name == battle["model_b"] and outcome < 2:
                outcome = 1 - outcome
            counts[outcome] += 1
        wins, losses, good, bad = counts
        total, decisive = len(selected), wins + losses
        half_numerator = 2 * wins + good + bad
        opponents = sorted({battle["model_b"] if battle["model_a"] == name else battle["model_a"]
                            for battle in selected})
        task_ids = sorted({battle["task_id"] for battle in selected})
        rows.append({
            "model": name, "is_new": flags[name], "outcomes": counts,
            "wins": wins, "losses": losses, "both_good": good, "both_bad": bad,
            "total": total, "decisive": decisive,
            "winrate": half_numerator / (2 * total) if total else None,
            "decisive_winrate": wins / decisive if decisive else None,
            "rate_half": {"numerator": half_numerator, "denominator": 2 * total},
            "rate_decisive": {"numerator": wins, "denominator": decisive},
            "task_count": len(task_ids), "task_ids": task_ids,
            "opponents": opponents, "opponent_count": len(opponents),
            "source_counts": _source_counts(selected),
            "battle_uids": [battle["uid"] for battle in selected],
        })
    # Rank exact fractions before converting to display percentages; tied models
    # share competition ranks even when their denominators differ.
    for mode in ("half", "decisive"):
        values = [Fraction(row[f"rate_{mode}"]["numerator"], row[f"rate_{mode}"]["denominator"])
                  for row in rows if row[f"rate_{mode}"]["denominator"]]
        for row in rows:
            rate = row[f"rate_{mode}"]
            row[f"rank_{mode}"] = (1 + sum(value > Fraction(rate["numerator"], rate["denominator"])
                                           for value in values)) if rate["denominator"] else None
            row[f"participants_{mode}"] = len(values)
    return rows


def build_dimension_data(
    battles: Iterable[dict[str, Any]],
    models: Iterable[str | dict[str, Any]],
    *,
    tasks_path: Path | str,
    classification_path: Path | str,
    taxonomy_path: Path | str | None = None,
) -> dict[str, Any]:
    """Group an exact scored battle pool without running agents, judges or BT.

    ``tasks_path`` is the original evaluation catalog. The classified catalog may
    remove tasks, but every scored battle must still have a validated category.
    Empty taxonomy categories and models without observations remain explicit.
    """
    tasks_path, classification_path = Path(tasks_path), Path(classification_path)
    taxonomy_path = Path(taxonomy_path) if taxonomy_path else classification_path.with_name("taxonomy.json")
    classified, taxonomy, provenance = _catalogs(tasks_path, classification_path, taxonomy_path)
    names, flags = _model_names(models)
    records, uids, combinations = [], set(), set()
    ruler = None
    for battle in battles:
        row = normalized_row(battle)
        if row is None:
            raise ValueError("dimension input must contain only scored battles")
        if row["task_id"] not in classified:
            raise ValueError(f"battle task has no classification: {row['task_id']}")
        if row["model_a"] not in flags or row["model_b"] not in flags:
            raise ValueError("battle model missing from model roster")
        metadata = {key: row[key] for key in ("judge_model", "prompt_sha256", "criteria_mode")}
        if ruler is not None and ruler != metadata:
            raise ValueError("mixed ruler metadata in dimension battle pool")
        ruler = metadata
        combination = (row["task_id"], *sorted((row["model_a"], row["model_b"])))
        if row["uid"] in uids or combination in combinations:
            raise ValueError("duplicate battle uid or pair/task combination")
        uids.add(row["uid"])
        combinations.add(combination)
        records.append(row)
    dimensions = []
    for category in taxonomy:
        task_ids = sorted(task_id for task_id, task in classified.items()
                          if task["classification"]["primary_code"] == category["code"])
        members = set(task_ids)
        selected = [battle for battle in records if battle["task_id"] in members]
        judge = [battle for battle in selected if battle["decided_by"] == "judge"]
        human = [battle for battle in selected if battle["decided_by"] == "human"]
        dimensions.append({
            **category, "task_ids": task_ids, "task_count": len(task_ids),
            "battle_count": len(selected), "judge_battle_count": len(judge),
            "human_battle_count": len(human),
            "played_task_count": len({battle["task_id"] for battle in selected}),
            "source_counts": _source_counts(selected),
            "rows": {"all": _rows(selected, names, flags),
                     "judge": _rows(judge, names, flags),
                     "human": _rows(human, names, flags)},
            "battle_uids": [battle["uid"] for battle in selected],
            "evidence": [{key: battle[key] for key in ("uid", "task_id", "model_a", "model_b", "outcome", "decided_by")}
                         for battle in selected],
        })
    return {
        "schema_version": "agent_arena_dimension_leaderboard.v1",
        "version": provenance["classification_version"],
        "classification_version": provenance["classification_version"],
        "battle_pool_sha256": hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest(),
        "models": names, "dimensions": dimensions, "provenance": provenance,
        "summary": {
            "models": len(names), "tasks": len(classified),
            "played_tasks": len({battle["task_id"] for battle in records}),
            "battles": len(records), "categories": len(taxonomy),
            "populated_categories": sum(bool(dimension["task_count"]) for dimension in dimensions),
            "empty_categories": sum(not dimension["task_count"] for dimension in dimensions),
            "source_counts": _source_counts(records),
        },
        "policy": {
            "weighting": "one_battle_one_vote", "ranking": "exact_fraction_competition",
            "default_rate": "decisive",
            "default_source": "human" if any(b["decided_by"] == "human" for b in records) else "judge",
            "half_formula": "(wins + 0.5 * (both_good + both_bad)) / total",
            "decisive_formula": "wins / (wins + losses)",
            "missing_rate": None,
        },
    }
