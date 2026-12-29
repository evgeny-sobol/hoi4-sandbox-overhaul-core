#!/usr/bin/env python3
"""Build the generated scenario catalog from per-mod TOML arc specs.

Reads `docs/scenarios/*.toml` in a mod directory, validates every spec
against the arc schema, and derives the catalog tables, the Mermaid diagrams,
the focus-boost closure and (in a later ticket) the telemetry labels.

Usage:
  python build_scenario_catalog.py <mod_dir> [--check] [--vanilla-root DIR]

`build` validates the specs, writes `docs/gdd/Scenarios Catalog.md` and
applies the focus-boost splice to the mod's `.include` files. `--check`
writes nothing and exits non-zero on any spec error or any spec-to-artifact
drift. Target tags are checked against the vanilla `common/country_tags`
registry when a vanilla root is available (default: the standard Steam
install); otherwise only the tag shape is checked.

Exit code: 0 on success, 1 on any error or drift.
"""
from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

STATUSES = ("ready", "draft")
TAG_RE = re.compile(r"^[A-Z]{3}$")
FUNC_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z_0-9]*$")
STEM_RE = re.compile(r"^[A-Za-z0-9_]+$")
# Focus ids are TAG_rest, with an optional lowercase namespace prefix for
# Rt56 wuw trees (wuw_HUN_...); the whole id must match, not just its tail.
FOCUS_ID_RE = re.compile(r"\b(?:[a-z]+_)?[A-Z]{2,4}_[A-Za-z0-9_]+\b")
JOIN_FILTERS = frozenset({"same_ideology", "same_continent"})

# Aggressor tag -> focus-graph file stem in docs/gdd/National Focuses/.
# Falls back to the lowercased tag when the mod names the file that way.
GRAPH_ALIASES = {
    "GER": "germany",
    "SOV": "soviet",
    "JAP": "japan",
    "ITA": "italy",
    "ENG": "uk",
    "USA": "usa",
    "FRA": "france",
    "HUN": "hungary",
    "POL": "poland",
    "ROM": "romania",
    "PER": "persia",
    "TUR": "turkey",
    "BRA": "brazil",
    "CHI": "china_nationalist_sea",
    "COL": "colombia",
    "YUG": "yugoslavia",
    "SAU": "saudi_arabia",
}


def stem_for(aggressor: str, data: dict | None = None) -> str:
    """Focus-tree file stem for an arc: the spec's optional `tree` override
    wins over GRAPH_ALIASES. One tag can run different trees per mod (Rt56
    Hungary plays hungary_wuw while vanilla Hungary plays hungary); the
    stem names both the graph (<tree>.md) and the splice include
    (<tree>.include)."""
    if data is not None:
        tree = data.get("tree")
        if isinstance(tree, str) and tree:
            return tree
    return GRAPH_ALIASES.get(aggressor, aggressor.lower())


def tree_stems(specs: list[tuple[str, dict]]) -> dict[str, str]:
    """Aggressor -> tree stem, first spec wins (conflicts are errors in
    validate_against, so every wired arc for an aggressor shares a stem)."""
    stems: dict[str, str] = {}
    for _, data in specs:
        agg = data.get("aggressor")
        if isinstance(agg, str) and agg not in stems:
            stems[agg] = stem_for(agg, data)
    return stems

DEFAULT_VANILLA = Path(r"C:\Games\Steam\steamapps\common\Hearts of Iron IV")


def load_toml(path: Path) -> tuple[dict | None, str | None]:
    try:
        with path.open("rb") as f:
            return tomllib.load(f), None
    except tomllib.TOMLDecodeError as e:
        return None, f"{path.name}: invalid TOML: {e}"
    except OSError as e:
        return None, f"{path.name}: unreadable: {e}"


def graph_focus_ids(graph_path: Path) -> set[str]:
    text = graph_path.read_text(encoding="utf-8", errors="replace")
    return set(FOCUS_ID_RE.findall(text))


def vanilla_tags(vanilla_root: Path | None) -> set[str] | None:
    if vanilla_root is None or not vanilla_root.is_dir():
        return None
    tags: set[str] = set()
    for p in (vanilla_root / "common" / "country_tags").glob("*.txt"):
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in re.finditer(r"^([A-Z]{3})\s*=", text, re.M):
            tags.add(m.group(1))
    return tags or None


def check_tag(tag: object, field: str, known: set[str] | None, errors: list[str], name: str) -> None:
    if not isinstance(tag, str) or not TAG_RE.match(tag):
        errors.append(f"{name}: {field} {tag!r} is not a 3-letter uppercase tag")
        return
    if known is not None and tag not in known:
        errors.append(f"{name}: {field} {tag!r} is not a known country tag")


# The two forms of the arc hold (docs/gdd/Scenarios.md "Arc schema"). Either form
# comes with HOLD_SHARED_KEYS; a gate never declares both.
HOLD_SHARED_KEYS = ("hold_max_months", "hold_reason")
HOLD_IDEOLOGY_KEYS = ("hold_ideology",)
HOLD_SUPPORT_KEYS = ("hold_support", "hold_support_min", "hold_support_focus")
SUPPORT_IDEOLOGIES = ("democratic", "communism", "fascism", "neutrality")


def has_hold(gate: object) -> bool:
    return isinstance(gate, dict) and ("hold_ideology" in gate or "hold_support" in gate)


def hold_passed_name(key: str) -> str:
    return f"sandbox_{key}_hold_passed"


def hold_focus_errors(name: str, data: dict, graph_path: Path, brings: str) -> list[str]:
    """The focus that brings the government must be on the path of every
    variant, or among the prerequisites of that path."""
    targets, paths = data.get("targets"), data.get("paths")
    if not isinstance(targets, dict) or not isinstance(paths, list):
        return []
    prereq, _excl = load_graph(graph_path)
    missing = []
    for variant in sorted(targets):
        keys = [f for path in paths if isinstance(path, dict) and variant in path.get("variants", targets)
                for f in path.get("focuses") or []]
        if brings not in set(keys) | full_closure(keys, prereq):
            missing.append(variant)
    if not missing:
        return []
    return [f"{name}: gate.hold_focus {brings!r} is not on the path of variant(s) {', '.join(missing)}"
            " nor among its prerequisites"]


def validate_spec(name: str, data: dict, graphs_dir: Path, known_tags: set[str] | None) -> list[str]:
    errors: list[str] = []

    def req(key: str, kind: type) -> object:
        if key not in data:
            errors.append(f"{name}: missing required field {key!r}")
            return None
        if not isinstance(data[key], kind):
            errors.append(f"{name}: field {key!r} must be {kind.__name__}, got {type(data[key]).__name__}")
            return None
        return data[key]

    spec_id = req("id", str)
    status = req("status", str)
    if isinstance(status, str) and status not in STATUSES:
        errors.append(f"{name}: status {status!r} must be one of {STATUSES}")
    aggressor = req("aggressor", str)
    if isinstance(aggressor, str):
        if not TAG_RE.match(aggressor):
            errors.append(f"{name}: aggressor {aggressor!r} is not a 3-letter uppercase tag")
    if isinstance(spec_id, str) and isinstance(aggressor, str):
        # The file may be named `<id>.toml` or grouped as `<aggressor>_<id>.toml`.
        if spec_id != name and name != f"{aggressor}_{spec_id}":
            errors.append(
                f"{name}: id {spec_id!r} does not match the file name "
                f"(expected {name!r} or {aggressor}_{spec_id!r})")
    number = data.get("number", None)
    if number is not None and (not isinstance(number, int) or isinstance(number, bool) or number < 1):
        errors.append(f"{name}: number must be a positive integer")
    if status == "ready" and number is None:
        errors.append(f"{name}: ready arcs require a number")

    targets = req("targets", dict)
    target_tags: list[str] = []
    variants: list[str] = []
    if isinstance(targets, dict):
        variants = sorted(targets)
        if not variants:
            errors.append(f"{name}: targets must declare at least one variant")
        for variant in variants:
            lst = targets[variant]
            if not isinstance(lst, list) or not lst or any(not isinstance(t, str) for t in lst):
                errors.append(f"{name}: targets.{variant} must be a non-empty list of tags")
                continue
            if len(lst) > 4:
                errors.append(f"{name}: targets.{variant} holds {len(lst)} tags; derail arms cover 1-4")
            for t in lst:
                check_tag(t, f"targets.{variant}", known_tags, errors, name)
                target_tags.append(t)

    key = data.get("key", None)
    if key is not None and (not isinstance(key, str) or not FUNC_NAME_RE.match(key)):
        errors.append(f"{name}: key must be an identifier naming the pin trigger and pick label")

    # Optional focus-tree stem override (per-mod trees for one tag, e.g.
    # Rt56 Hungary on hungary_wuw): absence keeps the GRAPH_ALIASES stem.
    tree = data.get("tree", None)
    if tree is not None and (not isinstance(tree, str) or not STEM_RE.match(tree)):
        errors.append(f"{name}: tree must be a focus-tree file stem identifier")

    # Optional DLC gate (ADR-0014): absence or an empty list means no gate.
    has_dlc = data.get("has_dlc", [])
    if not isinstance(has_dlc, list) or any(not isinstance(d, str) or not d.strip() for d in has_dlc):
        errors.append(f"{name}: has_dlc must be a list of non-empty strings")

    # Optional any-of DLC gate: at least one listed DLC must be owned, for
    # trees vanilla unlocks under alternative DLCs (e.g. Poland: United and
    # Ready or No Step Back). Absence or an empty list means no group.
    has_dlc_any = data.get("has_dlc_any", [])
    if not isinstance(has_dlc_any, list) or any(
            not isinstance(d, str) or not d.strip() for d in has_dlc_any):
        errors.append(f"{name}: has_dlc_any must be a list of non-empty strings")

    ladder = req("ladder", dict)
    if isinstance(ladder, dict):
        for key in ("crises_at_month", "peak_at_month"):
            v = ladder.get(key, None)
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                errors.append(f"{name}: ladder.{key} must be a non-negative integer")
        cm, pm = ladder.get("crises_at_month"), ladder.get("peak_at_month")
        if isinstance(cm, int) and isinstance(pm, int) and not cm < pm:
            errors.append(f"{name}: ladder.peak_at_month must be after ladder.crises_at_month")
        funcs = [ladder.get(key, None) for key in ("crises_func", "peak_func")]
        if any(f is not None for f in funcs):
            if any(not isinstance(f, str) or not FUNC_NAME_RE.match(f) for f in funcs):
                errors.append(f"{name}: ladder.crises_func and ladder.peak_func come as a pair of HSL function names")

    joiners = req("joiners", dict)
    if isinstance(joiners, dict):
        if joiners.get("select") != "top_n_by_scorer":
            errors.append(f"{name}: joiners.select must be 'top_n_by_scorer'")
        n = joiners.get("n", None)
        if not isinstance(n, int) or isinstance(n, bool) or n < 1:
            errors.append(f"{name}: joiners.n must be a positive integer")
        invite = joiners.get("invite_event", None)
        if not isinstance(invite, str) or not invite.strip():
            errors.append(f"{name}: joiners.invite_event must be a non-empty event id")
        require = joiners.get("require", [])
        if not isinstance(require, list) or any(r not in JOIN_FILTERS for r in require):
            errors.append(f"{name}: joiners.require must be a subset of {sorted(JOIN_FILTERS)}")
        elif len(require) != len(set(require)):
            errors.append(f"{name}: joiners.require has duplicate entries")

    gate = data.get("gate", None)
    if gate is not None:
        if not isinstance(gate, dict):
            errors.append(f"{name}: gate must be a table")
        else:
            if "ideology" in gate or "at_phase" in gate:
                if not isinstance(gate.get("ideology"), str):
                    errors.append(f"{name}: gate.ideology must be a string")
                if not isinstance(gate.get("at_phase"), str):
                    errors.append(f"{name}: gate.at_phase must be a string")
            ideology_form = "hold_ideology" in gate
            support_form = any(k in gate for k in HOLD_SUPPORT_KEYS)
            hold_present = ideology_form or support_form or any(k in gate for k in HOLD_SHARED_KEYS)
            if ideology_form and support_form:
                errors.append(f"{name}: gate takes hold_ideology or the hold_support fields, not both")
            elif hold_present:
                hold_keys = (HOLD_SUPPORT_KEYS if support_form else HOLD_IDEOLOGY_KEYS) + HOLD_SHARED_KEYS
                if any(k not in gate for k in hold_keys):
                    errors.append(f"{name}: gate hold fields come as a set {hold_keys}")
            if "hold_ideology" in gate and not isinstance(gate.get("hold_ideology"), str):
                errors.append(f"{name}: gate.hold_ideology must be a string")
            for field in ("hold_focus", "hold_lost"):
                if field in gate and not ideology_form:
                    errors.append(f"{name}: gate.{field} goes with gate.hold_ideology only")
            if "hold_lost" in gate and not (isinstance(gate["hold_lost"], str)
                                            and FUNC_NAME_RE.match(gate["hold_lost"])):
                errors.append(f"{name}: gate.hold_lost must be a scripted trigger name")
            if ideology_form and isinstance(data.get("number"), int) and not isinstance(gate.get("hold_focus"), str):
                errors.append(f"{name}: gate.hold_focus must name the focus that brings the government")
            if support_form:
                if gate.get("hold_support") not in SUPPORT_IDEOLOGIES:
                    errors.append(f"{name}: gate.hold_support must be one of {SUPPORT_IDEOLOGIES}")
                share = gate.get("hold_support_min")
                if not isinstance(share, (int, float)) or isinstance(share, bool) or not 0 <= share <= 1:
                    errors.append(f"{name}: gate.hold_support_min must be a number from 0 to 1")
                focus = gate.get("hold_support_focus")
                if not isinstance(focus, str) or not focus.strip():
                    errors.append(f"{name}: gate.hold_support_focus must be a focus of the aggressor")
                if not isinstance(data.get("key"), str):
                    errors.append(f"{name}: a support hold requires the spec to have a key")
            if ideology_form or support_form:
                cap = gate.get("hold_max_months")
                if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
                    errors.append(f"{name}: gate.hold_max_months must be a positive integer")
                reason = gate.get("hold_reason")
                if not isinstance(reason, str) or not reason.strip():
                    errors.append(f"{name}: gate.hold_reason must be a non-empty string")
                lfuncs = data.get("ladder") or {}
                if not (isinstance(lfuncs.get("crises_func"), str) and isinstance(lfuncs.get("peak_func"), str)):
                    errors.append(f"{name}: gate hold requires ladder crises_func and peak_func")
            cw_max = gate.get("civil_war_max_months", None)
            if cw_max is not None and (not isinstance(cw_max, int)
                                       or isinstance(cw_max, bool) or cw_max < 12):
                errors.append(f"{name}: gate.civil_war_max_months must be an integer >= 12")
            if (not hold_present and "ideology" not in gate and "at_phase" not in gate
                    and "civil_war_max_months" not in gate):
                errors.append(f"{name}: gate declares neither the derail pair nor the hold set")

    paths = req("paths", list)
    key_focuses: list[str] = []
    key_after: list[str] = []
    path_entries: list[tuple[frozenset, list[str]]] = []
    if isinstance(paths, list):
        if not paths:
            errors.append(f"{name}: paths must hold at least one path")
        for i, path in enumerate(paths):
            if not isinstance(path, dict):
                errors.append(f"{name}: paths[{i}] must be a table with focuses and optional variants")
                continue
            focuses = path.get("focuses", None)
            if not isinstance(focuses, list) or not focuses or any(not isinstance(f, str) for f in focuses):
                errors.append(f"{name}: paths[{i}].focuses must be a non-empty list of focus ids")
                continue
            entry_variants = path.get("variants", None)
            if entry_variants is None:
                entry_set = frozenset(variants)
            elif (not isinstance(entry_variants, list) or not entry_variants
                    or any(not isinstance(v, str) for v in entry_variants)):
                errors.append(f"{name}: paths[{i}].variants must be a non-empty list of variant keys")
                continue
            else:
                unknown = [v for v in entry_variants if v not in variants]
                if unknown:
                    errors.append(f"{name}: paths[{i}].variants {unknown} are not targets keys")
                    continue
                entry_set = frozenset(entry_variants)
            entry_after = path.get("after", None)
            after_list: list[str] = []
            if entry_after is not None:
                if (not isinstance(entry_after, list) or not entry_after
                        or any(not isinstance(f, str) for f in entry_after)):
                    errors.append(f"{name}: paths[{i}].after must be a non-empty list of focus ids")
                    continue
                after_list = list(entry_after)
            if not entry_set:
                errors.append(f"{name}: paths[{i}] covers no variant")
                continue
            key_focuses.extend(focuses)
            key_after.extend(after_list)
            path_entries.append((entry_set, focuses, tuple(after_list)))
    covered: set[str] = set()
    for entry_set, _focuses, _after in path_entries:
        covered |= set(entry_set)
    for variant in variants:
        if variant not in covered:
            errors.append(f"{name}: targets.{variant} is covered by no path")

    notes = req("notes", str)
    if isinstance(notes, str) and not notes.strip():
        errors.append(f"{name}: notes must not be empty")

    suppress = data.get("suppress", [])
    if not isinstance(suppress, list) or any(not isinstance(f, str) for f in suppress):
        errors.append(f"{name}: suppress must be a list of focus ids")
        suppress = []
    clash = sorted(set(suppress) & (set(key_focuses) | set(key_after)))
    if clash:
        errors.append(f"{name}: suppress focuses are also in a path: {clash}")

    grant = data.get("grant", None)
    if grant is not None:
        flags = grant.get("flags") if isinstance(grant, dict) else None
        keep = grant.get("keep_if_started") if isinstance(grant, dict) else None
        if (not isinstance(flags, list) or not flags
                or any(not isinstance(f, str) or not STEM_RE.match(f) for f in flags)):
            errors.append(f"{name}: grant.flags must be a list of country flag names")
        if not isinstance(keep, str):
            errors.append(f"{name}: grant.keep_if_started must be a focus of the aggressor")
        gate = data.get("gate")
        if has_hold(gate):
            # the hold derail parks the arc from the tick, past the release call
            errors.append(f"{name}: grant cannot be combined with a hold gate")
        if not isinstance(data.get("key"), str):
            errors.append(f"{name}: grant requires the spec to have a key")

    if isinstance(aggressor, str) and TAG_RE.match(aggressor) and (key_focuses or suppress or key_after):
        stem = stem_for(aggressor, data)
        graph_path = graphs_dir / f"{stem}.md"
        if not graph_path.is_file():
            tried = stem if stem in GRAPH_ALIASES.values() or stem == aggressor.lower() else stem
            errors.append(f"{name}: no focus graph for aggressor {aggressor} (tried {tried}.md)")
        else:
            graph_ids = graph_focus_ids(graph_path)
            for fid in key_focuses:
                if fid not in graph_ids:
                    errors.append(f"{name}: key focus {fid!r} not in {graph_path.name}")
            for fid in suppress:
                if fid not in graph_ids:
                    errors.append(f"{name}: suppress focus {fid!r} not in {graph_path.name}")
            for fid in key_after:
                if fid not in graph_ids:
                    errors.append(f"{name}: after focus {fid!r} not in {graph_path.name}")
            keep = grant.get("keep_if_started") if isinstance(grant, dict) else None
            if isinstance(keep, str) and keep not in graph_ids:
                errors.append(f"{name}: grant.keep_if_started focus {keep!r} not in {graph_path.name}")
            gate = data.get("gate")
            passed = gate.get("hold_support_focus") if isinstance(gate, dict) else None
            if isinstance(passed, str) and passed not in graph_ids:
                errors.append(f"{name}: gate.hold_support_focus {passed!r} not in {graph_path.name}")
            brings = gate.get("hold_focus") if isinstance(gate, dict) else None
            if isinstance(brings, str):
                errors.extend(hold_focus_errors(name, data, graph_path, brings))

    skip_if = data.get("skip_if", None)
    if skip_if is not None:
        if not isinstance(skip_if, str) or not FUNC_NAME_RE.match(skip_if):
            errors.append(f"{name}: skip_if must be a scripted trigger name")
        if not isinstance(data.get("key"), str):
            errors.append(f"{name}: skip_if requires the spec to have a key")

    skip_reasons = data.get("skip_reasons", None)
    if skip_reasons is not None:
        if not isinstance(skip_reasons, dict) or not all(
                FUNC_NAME_RE.match(label) and isinstance(trigger, str) and FUNC_NAME_RE.match(trigger)
                for label, trigger in skip_reasons.items()):
            errors.append(f"{name}: skip_reasons must map a log label to a scripted trigger name")
        else:
            taken = sorted(set(skip_reasons) & {"targets", "capitulated", "civil_war", "subject"})
            if taken:
                errors.append(f"{name}: skip_reasons labels already in use: {taken}")
        if not isinstance(data.get("key"), str):
            errors.append(f"{name}: skip_reasons requires the spec to have a key")

    return errors


def validate_mod(mod_dir: Path, vanilla_root: Path | None) -> tuple[int, list[str]]:
    specs, errors = load_all_specs(mod_dir)
    if errors and not specs:
        spec_dir = mod_dir / "docs" / "scenarios"
        if not spec_dir.is_dir():
            return 0, errors
    verrs_errors: list[str] = []
    count, verrs = validate_against(specs, mod_dir, vanilla_root)
    verrs_errors.extend(verrs)
    return count, errors + verrs_errors


NODE_RE = re.compile(r"^\s*(n\d+)(?:\(\(|\[\{?|\{)(.*?)(?:\)\)|\]|\})\s*$")
EDGE_RE = re.compile(r"^\s*(n\d+)\s*(-->|x--x)\s*(n\d+)")

# Aggressor tag -> country display name for the catalog grouping.
COUNTRY_NAMES = {
    "GER": "Germany",
    "SOV": "Soviet Union",
    "JAP": "Japan",
    "ITA": "Italy",
    "ENG": "United Kingdom",
    "USA": "United States",
    "FRA": "France",
    "HUN": "Hungary",
}

CATALOG_REL = Path("docs/gdd/Scenarios Catalog.md")
RELEASE_FUNC = "gen_scenario_release_grants"
PATH_TRIGGERS_REL = Path("common/scripted_triggers/99_sandbox_scenario_path_gen.hsl")
BOOST_ANCHOR = "      $ai_sandbox_modifier()"
BOOST_INSERT = "      +modifier:\n        $ai_scenario_focus_boost()\n"
BOOST_MARKER = "$ai_scenario_focus_boost"
# Completion-gated boost: one gate line per listed focus, the boost holds only
# once all of them are completed (docs/gdd/Scenarios.md "Paths").
GATE_MARKER = "$ai_scenario_focus_gate_after"

# Per-focus completion telemetry (issue 31): one +completion_reward block,
# appended at the end of the focus body, per focus in the boost plan. The
# builder owns it exactly as it owns the boost, so a rewire cannot ship a path
# without its sc_focus lines (docs/gdd/Scenarios.md "Hooks and telemetry").
FOCUS_LOG_MARKER = "$sandbox_log_sc_focus"


def gated_insert(variant: int, number: int = 0) -> str:
    """`variant` is the numeric id of `vidx`: a letter in the comparison reads
    as 0 in the engine."""
    if number:
        return f"      +modifier:\n        $ai_scenario_focus_boost_variant_arc({number}, {variant})\n"
    return f"      +modifier:\n        $ai_scenario_focus_boost_variant({variant})\n"


def boost_insert(number: int = 0) -> str:
    # Arc-scoped form (multi-arc aggressors only): the boost holds only
    # while the named arc is the live scenario. Number 0 keeps the legacy
    # unscoped shape used for single-arc aggressors.
    if number:
        return f"      +modifier:\n        $ai_scenario_focus_boost_arc({number})\n"
    return BOOST_INSERT


def after_insert(after: tuple[str, ...], number: int = 0) -> str:
    lines = ["      +modifier:"]
    for fid in after:
        lines.append(f"        {GATE_MARKER}({fid})")
    lines += ["        factor(5)", "        is_live_scenario_driving_aggressor()"]
    if number:
        lines.append(f"        global.sandbox_scenario == {number}")
    return "\n".join(lines) + "\n"


def log_insert(focus_id: str) -> str:
    return f"    +completion_reward:\n      $sandbox_log_sc_focus({focus_id})\n"


SUPPRESS_MARKER = "$ai_scenario_focus_suppress"


def suppress_insert(number: int = 0) -> str:
    if number:
        return f"      +modifier:\n        $ai_scenario_focus_suppress_arc({number})\n"
    return "      +modifier:\n        $ai_scenario_focus_suppress()\n"


def canonical_inserts() -> list[str]:
    """Every insert shape the splicer owns (plain plus any gated form)."""
    return [BOOST_INSERT]


def load_all_specs(mod_dir: Path) -> tuple[list[tuple[str, dict]], list[str]]:
    spec_dir = mod_dir / "docs" / "scenarios"
    if not spec_dir.is_dir():
        return [], [f"no spec directory: {spec_dir}"]
    out: list[tuple[str, dict]] = []
    errors: list[str] = []
    for path in sorted(spec_dir.glob("*.toml")):
        data, err = load_toml(path)
        if err is not None:
            errors.append(err)
            continue
        out.append((path.stem, data))
    return out, errors


def graph_nodes(text: str) -> dict[str, str]:
    """Node name -> focus id of a focus graph."""
    matches = (NODE_RE.match(raw) for raw in text.splitlines())
    return {m.group(1): m.group(2).strip().strip('"') for m in matches if m}


def load_graph(graph_path: Path) -> tuple[dict[str, set[str]], set[tuple[str, str]]]:
    """Focus graph: prerequisite map plus mutual-exclusion pairs."""
    text = graph_path.read_text(encoding="utf-8", errors="replace")
    id_by_node = graph_nodes(text)
    prereq: dict[str, set[str]] = {}
    excl: set[tuple[str, str]] = set()
    for raw in text.splitlines():
        e = EDGE_RE.match(raw)
        if not e:
            continue
        a, kind, b = e.groups()
        fa, fb = id_by_node.get(a), id_by_node.get(b)
        if not fa or not fb:
            continue
        if kind == "-->":
            prereq.setdefault(fb, set()).add(fa)
        else:
            excl.add(tuple(sorted((fa, fb))))
    return prereq, excl


def full_closure(seeds: list[str], prereq: dict[str, set[str]]) -> set[str]:
    seen: set[str] = set()
    frontier = list(seeds)
    while frontier:
        f = frontier.pop()
        for p in prereq.get(f, ()):
            if p not in seen:
                seen.add(p)
                frontier.append(p)
    return seen


def boost_set(keys: list[str], prereq: dict[str, set[str]], excl: set[tuple[str, str]]) -> set[str]:
    """Boost closure for one arc: keys plus every prerequisite ancestor.

    On a mutually exclusive fork where exactly one side is a key focus, only
    that side is boosted; a fork with no key side boosts both. A key focus is
    never dropped.
    """
    keyset = set(keys)
    need = set(keyset) | full_closure(keys, prereq)
    for a, b in excl:
        if a in need and b in need and (a in keyset) != (b in keyset):
            need.discard(b if a in keyset else a)
    return need


Tree = dict[str, tuple[list[list[str]], list[str], list[str]]]

# The game reads keywords without regard to case (`Focus = HUN_reform`).
TREE_OPEN_RE = re.compile(r"(?<![A-Za-z_])(?:shared_focus|joint_focus|focus)\s*=\s*\{", re.I)
TREE_ID_RE = re.compile(r"^\s*id\s*=\s*([^\s{}]+)", re.M | re.I)
TREE_PREREQ_RE = re.compile(r"(?<![A-Za-z_])prerequisite\s*=\s*\{([^}]*)\}", re.I)
TREE_MUTEX_RE = re.compile(r"(?<![A-Za-z_])mutually_exclusive\s*=\s*\{([^}]*)\}", re.I)
TREE_REF_RE = re.compile(r"(?<![A-Za-z_])focus\s*=\s*([^\s{}]+)", re.I)
# Strings first, so a `#` inside a quoted log line is not read as a comment.
TREE_NOISE_RE = re.compile(r'"(?:\\.|[^"\\\n])*"|#[^\n]*')
TREE_TOKEN_RE = re.compile(r'""|[{}]|[<>=]=?|[^\s{}<>=]+')
# Blocks that only group their children, so a condition inside them still holds.
TREE_WRAPPERS = frozenset({"AND", "CUSTOM_TRIGGER_TOOLTIP", "HIDDEN_TRIGGER"})


def tree_path_for(mod_dir: Path, aggressor: str, stem: str | None = None) -> Path:
    stem = stem or GRAPH_ALIASES.get(aggressor, aggressor.lower())
    return mod_dir / "common" / "national_focus" / f"{stem}.txt"


def _parse_items(tokens: list[str], i: int = 0) -> tuple[list[tuple], int]:
    """Clausewitz tokens up to the closing brace, as (key, value) pairs; a
    value is a nested list, a word, or None."""
    items: list[tuple] = []
    while i < len(tokens) and tokens[i] != "}":
        key, value = tokens[i], None
        i += 1
        if key == "{":
            key, i = "", i - 1
        elif i < len(tokens) and tokens[i][0] in "<>=":
            i += 1
        else:
            items.append((key, None))
            continue
        if i < len(tokens) and tokens[i] == "{":
            value, i = _parse_items(tokens, i + 1)
        elif i < len(tokens):
            value = tokens[i]
        i += 1
        items.append((key, value))
    return items, i


def _excluded_focuses(items: list[tuple], negated: bool = False) -> list[str]:
    """Focuses an `available` block certainly rules out once they are completed:
    `has_completed_focus` under NOT, or under NOT = { OR = ... }. Every child of
    a NOT is ruled out on its own; anything under OR, `if` or another scope is
    conditional and is left alone."""
    found: list[str] = []
    for key, value in items:
        upper = key.upper()
        if negated and key.lower() == "has_completed_focus" and isinstance(value, str):
            found.append(value)
        if not isinstance(value, list):
            continue
        if not negated:
            if upper == "NOT":
                found += _excluded_focuses(value, True)
            elif upper in TREE_WRAPPERS:
                found += _excluded_focuses(value)
        elif upper == "OR":
            found += _excluded_focuses(value, True)
        elif upper in TREE_WRAPPERS and len([k for k, _v in value if k.lower() != "tooltip"]) == 1:
            found += _excluded_focuses(value, True)
    return found


def _focus_blocks(text: str):
    """(focus id, body) of every focus of a compiled tree, noise removed."""
    for match in TREE_OPEN_RE.finditer(text):
        depth, end = 0, len(text)
        for i in range(match.end() - 1, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        block = text[match.end():end]
        ident = TREE_ID_RE.search(block)
        if ident:
            yield ident.group(1), block


def _is_bare_zero(value: object) -> bool:
    """A `modifier` block that holds `factor = 0` and no condition."""
    if not isinstance(value, list) or len(value) != 1:
        return False
    key, factor = value[0]
    return key.lower() == "factor" and isinstance(factor, str) and factor.strip("0.") == ""


def zero_weight_errors(mod_dir: Path, expected: dict, stems: dict[str, str]) -> list[str]:
    """A boosted focus whose compiled `ai_will_do` has an unconditional zero:
    the game honours it over the boost, so the AI never takes the focus."""
    errors: list[str] = []
    for agg, boosted in sorted(expected.items()):
        path = tree_path_for(mod_dir, agg, stems.get(agg))
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        text = TREE_NOISE_RE.sub(lambda m: '""' if m.group(0).startswith('"') else "", text)
        for focus, block in _focus_blocks(text):
            if focus not in boosted:
                continue
            items, _end = _parse_items(TREE_TOKEN_RE.findall(block))
            if any(k.lower() == "modifier" and _is_bare_zero(v)
                   for key, value in items if key.lower() == "ai_will_do" and isinstance(value, list)
                   for k, v in value):
                errors.append(f"{path.name}: {focus!r} is on an arc path and has an unconditional zero in ai_will_do")
    return errors


def load_tree(tree_path: Path) -> Tree:
    """Focus -> (prerequisite blocks, mutually exclusive focuses, focuses its
    `available` rules out).

    Read from the compiled tree, not the Mermaid graph: the graph merges every
    `prerequisite` block into one edge set, and the closed path test needs the
    difference between AND (separate blocks) and OR (one block). Mutual
    exclusion is made symmetric; an `available` exclusion stays one-way.
    """
    text = tree_path.read_text(encoding="utf-8-sig", errors="replace")
    text = TREE_NOISE_RE.sub(lambda m: '""' if m.group(0).startswith('"') else "", text)
    tree: Tree = {}
    for ident, block in _focus_blocks(text):
        groups = [TREE_REF_RE.findall(g) for g in TREE_PREREQ_RE.findall(block)]
        mutex = [f for g in TREE_MUTEX_RE.findall(block) for f in TREE_REF_RE.findall(g)]
        items, _end = _parse_items(TREE_TOKEN_RE.findall(block))
        ruled_out = [f for key, value in items if key.lower() == "available" and isinstance(value, list)
                     for f in _excluded_focuses(value)]
        excluded = [f for f in dict.fromkeys(ruled_out) if f not in mutex]
        tree[ident] = ([g for g in groups if g], mutex, excluded)
    for focus, (_groups, mutex, _excluded) in list(tree.items()):
        for other in mutex:
            if other in tree and focus not in tree[other][1]:
                tree[other][1].append(focus)
    return tree


TREE_HEAD_RE = re.compile(r"(?<![A-Za-z_])focus_tree\s*=\s*\{\s*id\s*=\s*([^\s{}]+)", re.I)


def tree_id(tree_path: Path) -> str | None:
    """Id of the compiled tree, as `has_focus_tree` names it."""
    text = tree_path.read_text(encoding="utf-8-sig", errors="replace")
    match = TREE_HEAD_RE.search(TREE_NOISE_RE.sub(lambda m: '""' if m.group(0).startswith('"') else "", text))
    return match.group(1) if match else None


def load_tree_ids(mod_dir: Path, specs: list[tuple[str, dict]], stems: dict[str, str]) -> dict[str, str]:
    """Aggressor -> tree id, for the aggressors whose compiled tree names one."""
    ids: dict[str, str] = {}
    for agg in {d["aggressor"] for _, d in specs}:
        path = tree_path_for(mod_dir, agg, stems.get(agg))
        if path.is_file() and (ident := tree_id(path)):
            ids[agg] = ident
    return ids


def _minimal(sets: set[frozenset[str]]) -> list[frozenset[str]]:
    out: list[frozenset[str]] = []
    for candidate in sorted(sets, key=lambda c: (len(c), sorted(c))):
        if not any(kept <= candidate for kept in out):
            out.append(candidate)
    return out


def focus_closers(tree: Tree, exclusions: bool = False) -> dict[str, list[frozenset[str]]]:
    """Per focus, every minimal set of taken focuses that closes it.

    With `exclusions`, a focus is also closed by the focuses its `available`
    rules out. Such a member is written `X!F`: X is taken and F, the focus
    carrying the condition, is not completed yet. It is one-way, so the
    contradiction check asks without it.

    A focus is closed by a taken focus it is mutually exclusive with, or when
    all alternatives of one of its prerequisite blocks are closed. An OR block
    therefore needs the union of one closing set per alternative, so the result
    can hold sets of several focuses. An alternative outside this tree never
    closes.
    """
    closers: dict[str, list[frozenset[str]]] = {
        f: _minimal({frozenset([m]) for m in mutex}
                    | ({frozenset([f"{x}!{f}"]) for x in excluded} if exclusions else set()))
        for f, (_g, mutex, excluded) in tree.items()
    }
    changed = True
    while changed:
        changed = False
        for focus, (groups, _mutex, _excluded) in tree.items():
            found = set(closers[focus])
            for group in groups:
                combined = [frozenset()]
                for alt in group:
                    combined = _minimal({a | b for a in combined for b in closers.get(alt, [])})
                    if not combined:
                        break
                found.update(combined)
            minimal = _minimal(found)
            if minimal != closers[focus]:
                closers[focus] = minimal
                changed = True
    return closers


def closing_sets(tree: Tree, keys: list[str]) -> list[frozenset[str]]:
    """Every minimal set of taken focuses that closes one of the key focuses."""
    closers = focus_closers(tree, exclusions=True)
    return _minimal({c for key in keys for c in closers.get(key, [])})


def legal_choice(tree: Tree, closers: dict[str, list[frozenset[str]]], wanted: list[str]) -> bool:
    """Whether one game can hold every wanted focus: a set closed under
    prerequisites with no two mutually exclusive focuses. Exact, by
    backtracking over the OR blocks. Focuses outside the tree are free."""

    def excluded(focus: str, chosen: frozenset[str]) -> bool:
        return any(c <= chosen for c in closers.get(focus, []))

    def blocks_of(focus: str) -> list[list[str]]:
        return [g for g in tree[focus][0] if all(a in tree for a in g)]

    def solve(chosen: frozenset[str], blocks: list[list[str]]) -> bool:
        blocks = [b for b in blocks if not any(a in chosen for a in b)]
        if not blocks:
            return True
        options = min(([a for a in b if not excluded(a, chosen)] for b in blocks), key=len)
        return any(solve(chosen | {a}, blocks + blocks_of(a)) for a in options)

    chosen: frozenset[str] = frozenset()
    blocks: list[list[str]] = []
    for focus in wanted:
        if focus not in tree or focus in chosen:
            continue
        if excluded(focus, chosen):
            return False
        chosen |= {focus}
        blocks += blocks_of(focus)
    return solve(chosen, blocks)


def path_contradictions(specs: list[tuple[str, dict]], trees: dict[str, Tree]) -> list[str]:
    """A variant whose key focuses no game can hold together can never finish
    its path, so its peak always waits for the fallback."""
    errors: list[str] = []
    closers = {agg: focus_closers(tree) for agg, tree in trees.items()}
    for name, data in specs:
        agg = data["aggressor"]
        for variant in sorted(variant_keys(data)):
            keys = [f for variants, focuses, _after in path_entries(data) if variant in variants
                    for f in focuses]
            for end in range(1, len(keys) + 1):
                if not legal_choice(trees[agg], closers[agg], keys[:end]):
                    errors.append(f"{name}: contradictory path in variant {variant}: "
                                  f"{keys[end - 1]} cannot be taken together with the focuses before it")
                    break
    return errors


def arc_closing_sets(data: dict, tree: Tree) -> list[frozenset[str]]:
    """Closing sets of one arc. The paths of every variant count: the variant
    is rolled after the arc is drawn, as with the war filter (issue 04)."""
    keys = [f for _variants, focuses, _after in path_entries(data) for f in focuses]
    return closing_sets(tree, keys)


def path_gate_name(key: str) -> str:
    return f"sandbox_{key}_path_closed"


def _taken(focus: str, pad: str) -> list[str]:
    """A focus the aggressor has completed or is working on."""
    return [
        f"{pad}has_completed_focus({focus})",
        f"{pad}raw focus_progress: {{",
        f"{pad}  focus = {focus}",
        f"{pad}  progress > 0",
        f"{pad}}}",
    ]


def grant_of(data: dict) -> tuple[list[str], str] | None:
    """(country flags, focus that keeps them) from the spec's `[grant]` table.

    The director sets the flags on the aggressor when it picks the arc, for a
    path focus whose `available` needs a flag the arc cannot earn by itself.
    A derail takes them back unless the keeping focus is completed or in
    progress.
    """
    grant = data.get("grant")
    if not isinstance(grant, dict) or not isinstance(data.get("number"), int):
        return None
    return list(grant["flags"]), grant["keep_if_started"]


def granted_marker(flag: str) -> str:
    """Set beside a granted flag, so a derail never clears an earned one."""
    return f"sandbox_granted_{flag}"


def grant_kept_name(key: str) -> str:
    return f"sandbox_{key}_grant_kept"


def render_grant_release(specs: list[tuple[str, dict]]) -> list[str]:
    """`gen_scenario_release_grants()`; emitted only when a spec has a grant.
    The hand tick calls it when the derail check parks the arc."""
    arms: list[str] = []
    for _name, data in sorted(specs, key=lambda nd: (nd[1].get("number") or 0, nd[0])):
        grant = grant_of(data)
        if grant is None:
            continue
        flags, agg = grant[0], data["aggressor"]
        arms += [
            f"  if global.sandbox_scenario == {data['number']} and country_exists({agg}):",
            f"    {agg}:",
        ]
        for flag in flags:
            arms += [
                f"      if has_country_flag({granted_marker(flag)}) and not {grant_kept_name(data['key'])}():",
                f"        clr_country_flag({flag})",
                f"        clr_country_flag({granted_marker(flag)})",
            ]
    return [f"{RELEASE_FUNC}():"] + arms if arms else []


def _closed_by(member: str, pad: str) -> list[str]:
    """Trigger lines of one member of a closing set, as one condition."""
    taken, _, unless = member.partition("!")
    if not unless:
        return [f"{pad}OR:", *_taken(taken, pad + "  ")]
    return [f"{pad}AND:", f"{pad}  OR:", *_taken(taken, pad + "    "),
            f"{pad}  not has_completed_focus({unless})"]


def render_path_triggers(specs: list[tuple[str, dict]], trees: dict[str, Tree]) -> str:
    """Generated scripted triggers, evaluated in the aggressor's scope."""
    out = [
        "# Generated from docs/scenarios/*.toml and the focus trees by",
        "# core/tools/build_scenario_catalog.py - do not edit by hand.",
        "",
    ]
    for _name, data in sorted(specs, key=lambda nd: (nd[1].get("number") or 0, nd[0])):
        key = data.get("key")
        if not isinstance(data.get("number"), int) or not isinstance(key, str):
            continue
        gate = data.get("gate")
        if isinstance(gate, dict) and "hold_support" in gate:
            # raw: the comparison is the one the focus writes in `available`
            share = f"{gate['hold_support_min']:.3f}".rstrip("0").rstrip(".")
            out.append(f"{hold_passed_name(key)}():")
            out.append("  OR:")
            out.append(f"    has_completed_focus({gate['hold_support_focus']})")
            out.append(f"    raw {gate['hold_support']} > {share}")
            out.append("")
        grant = grant_of(data)
        if grant is not None:
            out.append(f"{grant_kept_name(key)}():")
            out.append("  OR:")
            out.extend(_taken(grant[1], "    "))
            out.append("")
        brings, variants = hold_closed_sets(data, trees[data["aggressor"]])
        lost = gate.get("hold_lost") if isinstance(gate, dict) else None
        if brings or lost:
            out.extend(_held_closed_trigger(government_closed_name(key), brings, lost))
        for variant, closed in variants.items():
            out.extend(_held_closed_trigger(variant_closed_name(key, variant), closed))
        sets = arc_closing_sets(data, trees[data["aggressor"]])
        if sets:
            out.append(f"{path_gate_name(key)}():")
            out.append("  OR:")
            for closing in sets:
                if len(closing) == 1:
                    member = next(iter(closing))
                    # a plain fork joins the outer OR without a wrapper
                    out.extend(_closed_by(member, "    ") if "!" in member else _taken(member, "    "))
                    continue
                out.append("    AND:")
                for member in sorted(closing):
                    out.extend(_closed_by(member, "      "))
            out.append("")
    return "\n".join(out).rstrip() + "\n"


def government_closed_name(key: str) -> str:
    return f"sandbox_{key}_government_closed"


def variant_closed_name(key: str, variant: str) -> str:
    return f"sandbox_{key}_variant_{variant}_closed"


def _closed_behind(tree: Tree, keys: list[str]) -> list[tuple[frozenset[str], list[str]]]:
    """Closing sets of the key focuses, each with the keys it closes."""
    closers = focus_closers(tree, exclusions=True)
    return [(closing, [k for k in keys if any(c <= closing for c in closers.get(k, []))])
            for closing in closing_sets(tree, keys)]


def hold_closed_sets(data: dict, tree: Tree) -> tuple[list, dict[str, list]]:
    """What ends a held arc before its `hold_ideology` regime can come: the
    closing sets of `gate.hold_focus` while the arc has not had the government,
    and those of the whole path of each variant once it has had it."""
    gate = data.get("gate")
    if not isinstance(gate, dict) or "hold_focus" not in gate:
        return [], {}
    variants: dict[str, list] = {}
    for variant in variant_keys(data):
        keys = [f for vs, focuses, _after in path_entries(data) if variant in vs for f in focuses]
        sets = _closed_behind(tree, list(dict.fromkeys(keys)))
        if sets:
            variants[variant] = sets
    return _closed_behind(tree, [gate["hold_focus"]]), variants


def _held_closed_trigger(name: str, sets: list, lost: str | None = None) -> list[str]:
    """Completed focuses only: a focus being taken can still be cancelled. A
    focus that is already completed is never closed."""
    out = [f"{name}():", "  OR:"]
    if lost:
        out.append(f"    {lost}()")
    for closing, closed in sets:
        out.append("    AND:")
        for member in sorted(closing):
            taken, _, unless = member.partition("!")
            out.append(f"      has_completed_focus({taken})")
            if unless and [unless] != closed:
                out.append(f"      not has_completed_focus({unless})")
        if len(closed) == 1:
            out.append(f"      not has_completed_focus({closed[0]})")
        else:
            out.append("      OR:")
            out.extend(f"        not has_completed_focus({focus})" for focus in closed)
    return out + [""]


def graph_path_for(mod_dir: Path, aggressor: str, stem: str | None = None) -> Path:
    stem = stem or GRAPH_ALIASES.get(aggressor, aggressor.lower())
    return mod_dir / "docs" / "gdd" / "National Focuses" / f"{stem}.md"


def variant_keys(data: dict) -> list[str]:
    """Declared target variants, sorted. Non-empty for valid specs."""
    return sorted(data["targets"])


def vidx(data: dict, variant: str) -> int:
    """Numeric id of a variant. HoI4 variables are floats: bare-word enum
    literals (a/b) do not survive a write/read round trip, so the engine
    only ever sees these indices. Letters stay in log labels only."""
    return variant_keys(data).index(variant)


def path_entries(data: dict) -> list[tuple[frozenset, list[str], tuple[str, ...]]]:
    """(variants, focuses, after) per path. A missing variants field means
    shared; a missing after field means the boost is unconditional."""
    keys = variant_keys(data)
    out = []
    for path in data["paths"]:
        vs = path.get("variants", None)
        after = path.get("after", None)
        out.append((
            frozenset(keys) if vs is None else frozenset(vs),
            list(path["focuses"]),
            tuple(after) if isinstance(after, list) else (),
        ))
    return out


def boost_plan(data: dict, prereq: dict[str, set[str]], excl: set[tuple[str, str]]) -> tuple[dict[str, tuple[frozenset | None, tuple[str, ...]]], list[str]]:
    """Focus -> (variant gate or None, completion gate tuple), plus errors.

    Closure runs per path. A focus used in every variant with no path gate
    stays plain; a focus in a strict subset of variants takes the variant
    gate; a focus whose paths all carry `after` takes the completion gate
    (every listed focus completed). A focus in any ungated path stays plain.
    Two distinct gates on one focus are ambiguous and reported.
    """
    keys = variant_keys(data)
    uses: dict[str, set[str]] = {}
    ungated: set[str] = set()
    gates: dict[str, set[tuple[str, ...]]] = {}
    for variants, focuses, after in path_entries(data):
        keep = boost_set(focuses, prereq, excl)
        for fid in keep:
            uses.setdefault(fid, set()).update(variants)
            if after:
                gates.setdefault(fid, set()).add(after)
            else:
                ungated.add(fid)
    errors: list[str] = []
    out: dict[str, tuple[frozenset | None, tuple[str, ...]]] = {}
    for fid, vs in uses.items():
        variant = None if set(vs) >= set(keys) else frozenset(vs)
        if fid in ungated or not gates.get(fid):
            after: tuple[str, ...] = ()
        elif len(gates[fid]) > 1:
            errors.append(f"{data.get('id', '?')}: conflicting after gates on {fid!r}: {sorted(gates[fid])}")
            after = ()
        else:
            after = next(iter(gates[fid]))
        if variant is not None and after:
            errors.append(f"{data.get('id', '?')}: {fid!r} is both variant-gated and after-gated (unsupported)")
        out[fid] = (variant, after)
    return out, errors


def path_tail(data: dict, variant: str) -> str:
    """Last focus of the first path listing the variant (file order)."""
    for variants, focuses, _after in path_entries(data):
        if variant in variants:
            return focuses[-1]
    raise KeyError(f"no path covers variant {variant!r}")


def arc_title(spec_id: str) -> str:
    return spec_id.replace("_", " ").capitalize()


def short_focus(fid: str, aggressor: str) -> str:
    prefix = aggressor + "_"
    return fid[len(prefix):] if fid.startswith(prefix) else fid


def render_diagram(number: int, keys: list[str], prereq: dict[str, set[str]],
                   excl: set[tuple[str, str]]) -> list[str]:
    """Mermaid diagram over the boost set, so it cannot disagree with it."""
    keyset = set(keys)
    keep = boost_set(keys, prereq, excl)
    kept_edges = [(p, b) for b in keep for p in prereq.get(b, ()) if p in keep]
    has_parent = {b for _, b in kept_edges}
    rootset = {f for f in keep if f not in has_parent}
    out = ["```mermaid", "flowchart TD", f"    subgraph arc{number}"]
    for fid in sorted(keep):
        if fid in rootset:
            out.append(f'        {fid}(["{fid}"])')
        elif fid in keyset:
            out.append(f'        {fid}[["{fid}"]]')
        else:
            out.append(f'        {fid}["{fid}"]')
    for p, b in sorted(set(kept_edges)):
        out.append(f"        {p} --> {b}")
    for a, b in sorted(excl):
        if a in keep and b in keep:
            out.append(f"        {a} x--x {b}")
    out.append("    end")
    out.append("```")
    return out


def render_catalog(specs: list[tuple[str, dict]], graphs: dict[str, tuple[dict, set]]) -> str:
    """Full catalog text: tables, notes and diagrams, deterministic."""
    by_agg: dict[str, list[tuple[str, dict]]] = {}
    for name, data in specs:
        by_agg.setdefault(data["aggressor"], []).append((name, data))
    for arcs in by_agg.values():
        arcs.sort(key=lambda nd: (nd[1].get("number") or 0, nd[0]))
    ordered_aggs = sorted(by_agg, key=lambda a: min(d.get("number") or 0 for _, d in by_agg[a]))

    out = [
        "# Scenarios Catalog",
        "",
        "Generated from `docs/scenarios/*.toml` by `core/tools/build_scenario_catalog.py` -",
        "do not edit by hand. The arc schema lives in `docs/gdd/Scenarios.md`.",
        "",
        "## Reading a diagram",
        "",
        "- `([id])` rounded - a branch entry / path root.",
        "- `[[id]]` double-bordered - a key focus the director boosts and logs.",
        "- `[id]` plain - an intermediate prerequisite, boosted as part of the path closure.",
        "- `A --> B` - B requires A.",
        "- `A x--x B` - mutually exclusive: taking one hides the other.",
        "",
    ]
    for agg in ordered_aggs:
        arcs = by_agg[agg]
        stem = stem_for(agg, arcs[0][1] if arcs else None)
        country = COUNTRY_NAMES.get(agg, stem.capitalize())
        out.append(f"## {country}")
        out.append("")
        vkeys = sorted({v for _, d in arcs for v in d["targets"]})
        out.append("| # | Aggressor | Arc | " + " | ".join(f"Variant {v}" for v in vkeys) + " | Key focuses | Status |")
        out.append("|" + "---|" * (5 + len(vkeys)))
        for name, data in arcs:
            keys = [f for _, plist, _after in path_entries(data) for f in plist]
            shorts = ", ".join(f"`{short_focus(f, agg)}`" for f in keys)
            cols = " | ".join(", ".join(data["targets"].get(v, ())) for v in vkeys)
            out.append(
                f"| {data.get('number', '-')} | {agg} | {arc_title(data['id'])} "
                f"| {cols} | {shorts} | {data['status']} |"
            )
        out.append("")
        prereq, excl = graphs[agg]
        for name, data in arcs:
            keys = [f for _, plist, _after in path_entries(data) for f in plist]
            out.append(f"### Arc {data.get('number', '-')}: {arc_title(data['id'])}")
            out.append("")
            out.append(data["notes"].strip())
            out.append("")
            out.append(render_labels(specs, data["id"]))
            out.append("")
            out.extend(render_diagram(data.get("number") or 0, keys, prereq, excl))
            out.append("")
    return "\n".join(out).rstrip() + "\n"


def split_include_blocks(text: str) -> list[tuple[str, int, int]]:
    """Split an .include file into (focus id, body start, body end) spans."""
    heads = [(m.group(1), m.start()) for m in re.finditer(r"^  focus\[id = ([A-Za-z0-9_]+)\]:", text, re.M)]
    spans = []
    for i, (fid, start) in enumerate(heads):
        end = heads[i + 1][1] if i + 1 < len(heads) else len(text)
        spans.append((fid, start, end))
    return spans


def required_inserts(gates: list[tuple[int, frozenset | None, tuple[str, ...]]]) -> list[str]:
    """Canonical splice lines for one focus: one insert set per owning arc
    (plain when shared, one gated modifier per variant in the set, or a
    completion-gated modifier). Arc number 0 is the legacy unscoped form
    for single-arc aggressors; multi-arc aggressors carry real numbers."""
    out: list[str] = []
    for number, variant, after in gates:
        if after:
            out.append(after_insert(after, number))
        elif variant is None:
            out.append(boost_insert(number))
        else:
            out.extend(gated_insert(v, number) for v in sorted(variant))
    return out


# The `after` splice also matches the trigger it was written with before ticket
# 110, so a rebuild replaces it.
CANONICAL_RE = re.compile(
    r"      \+modifier:\n(?:"
    r"        \$ai_scenario_focus_boost(?:_variant_arc|_arc|_variant)?\([^)\n]*\)"
    r"|"
    r"(?:        \$ai_scenario_focus_gate_after\([^)\n]*\)\n)+        factor\(5\)\n        is_live_scenario_(?:driving_)?aggressor\(\)(?:\n        global\.sandbox_scenario == \d+)?"
    r")\n"
)
FOCUS_LOG_RE = re.compile(r"    \+completion_reward:\n      \$sandbox_log_sc_focus\([^)\n]*\)\n")
SUPPRESS_RE = re.compile(r"      \+modifier:\n        \$ai_scenario_focus_suppress(?:_arc)?\([^)\n]*\)\n")


def boost_shape_label(gates: list[tuple[int, frozenset | None, tuple[str, ...]]]) -> str:
    parts: list[str] = []
    for number, variant, after in gates:
        if after:
            base = f"after {sorted(after)}"
        elif variant is None:
            base = "plain"
        else:
            base = f"gated {sorted(variant)}"
        parts.append(f"arc {number} {base}" if number else base)
    return ", ".join(parts)


def check_splice_file(path: Path, expected: dict[str, list[tuple[int, frozenset | None, tuple[str, ...]]]], suppressed: dict[str, list[int]]) -> tuple[set[str], set[str], list[str]]:
    """Return (missing, unexpected, errors) for one .include file.

    Three owned splices: the boost modifier, the sc_focus completion_reward
    block, and the suppress modifier (factor 0 for the AI while the arc is
    live). A focus in the boost plan must carry its boost shape and one
    sc_focus block; a focus in the suppress set must carry the suppress
    modifier; a focus outside both carrying any marker is unexpected. A marker
    the canonical regex does not own is an error, never converged silently.
    """
    text = path.read_text(encoding="utf-8")
    spans = {fid: (s, e) for fid, s, e in split_include_blocks(text)}
    boosted: set[str] = set()
    logged: set[str] = set()
    suppressed_present: set[str] = set()
    errors: list[str] = []
    for fid, start, end in split_include_blocks(text):
        block = text[start:end]
        if BOOST_MARKER in block or GATE_MARKER in block:
            boosted.add(fid)
        if FOCUS_LOG_MARKER in block:
            logged.add(fid)
        if SUPPRESS_MARKER in block:
            suppressed_present.add(fid)
    for fid in sorted(expected):
        if fid not in spans:
            continue
        block = text[spans[fid][0]:spans[fid][1]]
        for ins in required_inserts(expected[fid]):
            if ins not in block:
                want = boost_shape_label(expected[fid])
                errors.append(f"{path.name}: {fid!r} lacks the {want} boost; run build")
        if log_insert(fid) not in block:
            errors.append(f"{path.name}: {fid!r} lacks the sc_focus log; run build")
    # Suppress and boost coexist only across arcs (multi-arc aggressors):
    # scoped inserts each hold under their own arc, so a focus boosted by
    # one arc and suppressed by another is the expected shape there. A
    # suppressed-only focus still carrying a boost is drift.
    for fid in sorted(suppressed):
        if fid not in spans:
            errors.append(f"{path.name}: suppressed focus {fid!r} not found")
            continue
        block = text[spans[fid][0]:spans[fid][1]]
        for arc_no in suppressed[fid]:
            if suppress_insert(arc_no) not in block:
                errors.append(f"{path.name}: {fid!r} lacks the suppress modifier; run build")
        if fid not in expected and (
                BOOST_MARKER in block or GATE_MARKER in block or FOCUS_LOG_MARKER in block):
            errors.append(f"{path.name}: suppressed focus {fid!r} is still boosted; run build")
    for fid in sorted(boosted | logged | suppressed_present):
        if fid not in expected and fid not in suppressed:
            continue
        block = text[spans[fid][0]:spans[fid][1]]
        if (BOOST_MARKER in block or GATE_MARKER in block) and CANONICAL_RE.search(block) is None:
            errors.append(f"{path.name}: non-canonical boost in {fid!r}; run build or fix by hand")
        if FOCUS_LOG_MARKER in block and FOCUS_LOG_RE.search(block) is None:
            errors.append(f"{path.name}: non-canonical sc_focus in {fid!r}; run build or fix by hand")
        if SUPPRESS_MARKER in block and SUPPRESS_RE.search(block) is None:
            errors.append(f"{path.name}: non-canonical suppress in {fid!r}; run build or fix by hand")
    unexpected = (boosted | logged | suppressed_present) - set(expected) - set(suppressed)
    return set(expected) - boosted, unexpected, errors


def apply_splice_file(path: Path, expected: dict[str, list[tuple[int, frozenset | None, tuple[str, ...]]]], suppressed: dict[str, list[int]]) -> tuple[int, int, list[str]]:
    """Converge one .include file to the expected boost + sc_focus + suppress plan.

    Returns (added, removed, errors). For a boosted focus the required boost
    inserts go after the sandbox-modifier anchor and one sc_focus block is
    appended at the end of the body; a suppressed focus gets the factor-0
    modifier after the same anchor; canonical inserts a focus should no longer
    carry come out. A focus outside both sets is stripped of all three splices
    (issue 30: no migration mode). Anything the canonical shapes do not own is
    an error, never silently rewritten.
    """
    text = path.read_text(encoding="utf-8")
    added, removed = 0, 0
    errors: list[str] = []

    def spans() -> dict[str, tuple[int, int]]:
        return {fid: (s, e) for fid, s, e in split_include_blocks(text)}

    for fid in sorted(set(expected) | set(suppressed)):
        if fid not in spans():
            errors.append(f"{path.name}: expected focus {fid!r} not found")
            continue
        start, end = spans()[fid]
        block = text[start:end]
        if fid in expected:
            for ins in required_inserts(expected[fid]):
                if ins in block:
                    continue
                pos = block.find(BOOST_ANCHOR + "\n")
                if pos < 0:
                    errors.append(f"{path.name}: no splice anchor in {fid!r}")
                    continue
                at = start + pos + len(BOOST_ANCHOR) + 1
                text = text[:at] + ins + text[at:]
                added += 1
                start, end = spans()[fid]
                block = text[start:end]
            if log_insert(fid) not in block:
                if FOCUS_LOG_MARKER in block and FOCUS_LOG_RE.search(block) is None:
                    errors.append(f"{path.name}: non-canonical sc_focus in {fid!r}; remove by hand")
                else:
                    body = block.rstrip("\n")
                    trailing = block[len(body):] or "\n"
                    text = text[:start] + body + "\n" + log_insert(fid) + trailing + text[end:]
                    added += 1
                    start, end = spans()[fid]
                    block = text[start:end]
            want = set(required_inserts(expected[fid]))
            found = set(CANONICAL_RE.findall(block))
            for stale in sorted(found - want):
                text = text[:start] + block.replace(stale, "", 1) + text[spans()[fid][1]:]
                removed += 1
                start, end = spans()[fid]
                block = text[start:end]
        else:
            # Suppressed (or dropped): strip any canonical boost/log still on it.
            # Suppress wins over boost: a suppressed OR alternative is not
            # boosted (expected_boosts already dropped it).
            new_block, n1 = CANONICAL_RE.subn("", block)
            new_block, n2 = FOCUS_LOG_RE.subn("", new_block)
            if n1 or n2:
                if BOOST_MARKER in new_block or GATE_MARKER in new_block or FOCUS_LOG_MARKER in new_block:
                    errors.append(f"{path.name}: non-canonical boost/log in {fid!r}; remove by hand")
                else:
                    text = text[:start] + new_block + text[end:]
                    removed += n1 + n2
                    start, end = spans()[fid]
                    block = text[start:end]
        want_sup = {suppress_insert(a) for a in suppressed.get(fid, [])}
        for ins in sorted(want_sup):
            if ins in block:
                continue
            pos = block.find(BOOST_ANCHOR + "\n")
            if pos < 0:
                errors.append(f"{path.name}: no splice anchor in {fid!r}")
            else:
                at = start + pos + len(BOOST_ANCHOR) + 1
                text = text[:at] + ins + text[at:]
                added += 1
                start, end = spans()[fid]
                block = text[start:end]
        if SUPPRESS_MARKER in block:
            for stale in sorted(set(SUPPRESS_RE.findall(block)) - want_sup):
                text = text[:start] + block.replace(stale, "", 1) + text[spans()[fid][1]:]
                removed += 1
                start, end = spans()[fid]
                block = text[start:end]
            if SUPPRESS_MARKER in block and SUPPRESS_RE.search(block) is None:
                errors.append(f"{path.name}: non-canonical suppress in {fid!r}; remove by hand")
    for _fid in [fid for fid, _s, _e in split_include_blocks(text)]:
        start, end = spans()[_fid]
        block = text[start:end]
        if _fid not in expected and _fid not in suppressed and (
                BOOST_MARKER in block or GATE_MARKER in block or FOCUS_LOG_MARKER in block or SUPPRESS_MARKER in block):
            new_block, n1 = CANONICAL_RE.subn("", block)
            new_block, n2 = FOCUS_LOG_RE.subn("", new_block)
            new_block, n3 = SUPPRESS_RE.subn("", new_block)
            if ((n1 == 0 and n2 == 0 and n3 == 0)
                    or BOOST_MARKER in new_block or GATE_MARKER in new_block or FOCUS_LOG_MARKER in new_block or SUPPRESS_MARKER in new_block):
                errors.append(f"{path.name}: non-canonical boost/log/suppress in {_fid!r}; remove by hand")
                continue
            text = text[:start] + new_block + text[end:]
            removed += 1
    if added or removed:
        path.write_text(text, encoding="utf-8")
    return added, removed, errors


def include_path_for(mod_dir: Path, aggressor: str, stem: str | None = None) -> Path:
    stem = stem or GRAPH_ALIASES.get(aggressor, aggressor.lower())
    path = mod_dir / "common" / "national_focus" / f"{stem}.include"
    # A tree the fork's compile root lacks keeps its source under a name the
    # HSL compiler skips; tools/compile_hand_copy.py builds its .txt.
    hand = path.with_name(f"{stem}.include.vanilla")
    return hand if hand.is_file() and not path.is_file() else path


def spec_aggressors(specs: list[tuple[str, dict]]) -> set[str]:
    """Every spec aggressor, wired or not: an unwired spec's include is still
    converged so its stale splices come out."""
    return {d["aggressor"] for _, d in specs
            if isinstance(d.get("aggressor"), str) and TAG_RE.match(d["aggressor"])}


SCENARIO_HSL_REL = Path("common/scripted_effects/99_sandbox_scenarios.hsl")
GEN_HSL_REL = Path("common/scripted_effects/99_sandbox_scenarios_gen.hsl")
RESTRAINT_HSL_REL = Path("common/ai_strategy/99_sandbox_scenario_restraint_gen.hsl")
LABEL_RE = re.compile(r"\$sandbox_log_sc\((sc_goal|sc_justify),\s*([A-Za-z_0-9]+)\)")


def pact_refusal_lines(other: str) -> list[str]:
    """The AI neither offers `other` a non-aggression pact nor accepts one."""
    lines = []
    for kind in ("diplo_action_desire", "diplo_action_acceptance"):
        lines.extend([
            "  ai_strategy:",
            f"    type({kind})",
            f"    id({other})",
            "    target(non_aggression_pact)",
            "    value(-5000)",
        ])
    lines.append("")
    return lines


def render_restraint_hsl(specs: list[tuple[str, dict]]) -> str:
    """Emit the war-restraint and pact-refusal ai_strategy blocks.

    One block per arc target tag, and one reversed block per aggressor tag that
    holds it back from any other country it holds a war goal on. The reversed
    `enable` runs in the held country and the strategy lands on `id`.

    While an arc is live, each side of an aggressor-target pair also refuses
    the other a new pact. Neither block is reversed: the strategy belongs to
    the country that runs `enable`. A pact already in force is left alone.
    """
    tags: set[str] = set()
    for _, data in specs:
        targets = data.get("targets") or {}
        for variant in targets.values():
            if isinstance(variant, list):
                for tag in variant:
                    if isinstance(tag, str) and TAG_RE.match(tag):
                        tags.add(tag)
    lines = [
        "# Generated from docs/scenarios/*.toml by core/tools/build_scenario_catalog.py -",
        "# do not edit by hand. Per-target war-declaration restraint (spec .scratch/force-assessment).",
        "",
    ]
    for tag in sorted(tags):
        lines.extend([
            f"sandbox_restraint_{tag}:",
            "  allowed:",
            "    always()",
            "  enable:",
            "    is_live_scenario_driving_aggressor()",
            f"    country_exists({tag})",
            f"    {tag} in global.sandbox_targets[]",
            f"    {tag}->has_country_flag(sandbox_scenario_hold)",
            "  abort_when_not_enabled()",
            "  ai_strategy:",
            "    type(declare_war)",
            f"    id({tag})",
            "    value(-2000)",
            "  ai_strategy:",
            "    type(conquer)",
            f"    id({tag})",
            "    value(-200)",
            "",
        ])
    for tag in sorted(tags):
        lines.extend([
            f"sandbox_no_pact_{tag}:",
            "  allowed:",
            "    always()",
            "  enable:",
            "    is_live_scenario_driving_aggressor()",
            f"    country_exists({tag})",
            f"    {tag} in global.sandbox_targets[]",
            f"    not has_non_aggression_pact_with({tag})",
            "  abort_when_not_enabled()",
            *pact_refusal_lines(tag),
        ])
    for agg in sorted(spec_aggressors(specs)):
        lines.extend([
            f"sandbox_no_pact_with_{agg}:",
            "  allowed:",
            "    always()",
            "  enable:",
            "    THIS in global.sandbox_targets[]",
            f"    country_exists({agg})",
            f"    {agg}->is_live_scenario_driving_aggressor()",
            f"    not has_non_aggression_pact_with({agg})",
            "  abort_when_not_enabled()",
            *pact_refusal_lines(agg),
        ])
    for agg in sorted(spec_aggressors(specs)):
        lines.extend([
            f"{war_goal_hold_name(agg)}:",
            "  reversed()",
            "  allowed:",
            "    always()",
            "  enable:",
            f"    country_exists({agg})",
            f"    {agg}->is_live_scenario_driving_aggressor()",
            f"    {agg}->has_wargoal_against(PREV)",
            f"    not has_war_with({agg})",
            "    not THIS in global.sandbox_targets[]",
            "    not has_country_flag(sandbox_scenario_war_allowed)",
            "  abort_when_not_enabled()",
            "  ai_strategy:",
            "    type(declare_war)",
            f"    id({agg})",
            "    value(-2000)",
            "  ai_strategy:",
            "    type(conquer)",
            f"    id({agg})",
            "    value(-200)",
            "",
        ])
    return "\n".join(lines)


def war_goal_hold_name(agg: str) -> str:
    return f"sandbox_war_goal_hold_{agg}"


def war_goal_hold_errors(mod_dir: Path, specs: list[tuple[str, dict]]) -> list[str]:
    """Every arc aggressor has its reversed war-goal hold block on disk."""
    path = mod_dir / RESTRAINT_HSL_REL
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    have = set(re.findall(r"^(sandbox_war_goal_hold_\w+):\n  reversed\(\)$", text, re.M))
    return [f"no war-goal hold block for aggressor {agg} ({RESTRAINT_HSL_REL.as_posix()})"
            for agg in sorted(spec_aggressors(specs)) if war_goal_hold_name(agg) not in have]


def expected_labels(specs: list[tuple[str, dict]]) -> dict[str, set[str]]:
    """Expected telemetry labels derived from the specs.

    `sc_goal` covers every declared pair in both directions; `sc_justify`
    covers the aggressor-to-target direction. Always lowercase.
    """
    out = {"sc_goal": set(), "sc_justify": set()}
    for _, data in specs:
        if not is_wired(data):
            continue
        agg = data["aggressor"].lower()
        for variant in data["targets"]:
            for tgt in data["targets"][variant]:
                t = tgt.lower()
                out["sc_goal"].add(f"{agg}_on_{t}")
                out["sc_goal"].add(f"{t}_on_{agg}")
                out["sc_justify"].add(f"{agg}_on_{t}")
    return out


FUNC_HEAD_RE = re.compile(r"^(sandbox_\w+)\(\):$")
ARC_NUM_RE = re.compile(r"global\.sandbox_scenario == (\d+)")


def label_occurrences(mod_dir: Path) -> list[tuple[str, str, str, int | None]]:
    """Every sc_goal/sc_justify log line as (line, label, source file, arc).

    Both the hand catalog and the generated sibling are scanned, without
    deduplication. The arc comes from the enclosing `sandbox_scenario == N`
    guard, so a label shared by two arcs (each arc logs its own direction of
    a common pair) is attributed to the arc that logs it; lines outside any
    guard carry None. A case-drifted copy must not hide behind a correct one.
    """
    out: list[tuple[str, str, str, int | None]] = []
    for rel in (SCENARIO_HSL_REL, GEN_HSL_REL):
        path = mod_dir / rel
        if not path.is_file():
            continue
        arc: int | None = None
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if FUNC_HEAD_RE.match(line):
                arc = None
                continue
            if line.startswith(("if", "elif")):
                m = ARC_NUM_RE.search(line)
                if m:
                    arc = int(m.group(1))
            for kind, label in LABEL_RE.findall(raw):
                if kind in ("sc_goal", "sc_justify"):
                    out.append((kind, label, rel.as_posix(), arc))
    return out


def check_labels(mod_dir: Path, specs: list[tuple[str, dict]]) -> list[str]:
    errors: list[str] = []
    expected = expected_labels(specs)
    spec_numbers = {d["number"] for _, d in specs if isinstance(d.get("number"), int)}
    occurrences = label_occurrences(mod_dir)
    seen: dict[str, set[str]] = {"sc_goal": set(), "sc_justify": set()}
    in_gen: dict[str, set[str]] = {"sc_goal": set(), "sc_justify": set()}
    for line, exact, source, _ in occurrences:
        lowered = exact.lower()
        seen[line].add(lowered)
        if source == GEN_HSL_REL.as_posix():
            in_gen[line].add(lowered)
        if lowered in expected[line]:
            if exact != lowered:
                errors.append(f"{line} label {exact!r} differs in case; want {lowered!r} ({source})")
        elif source == GEN_HSL_REL.as_posix():
            # The generated file mirrors the specs exactly: any label there
            # that no spec expects is a rogue hand-edit, named on the spot.
            # Hand-catalog labels outside the inventory belong to arcs without
            # specs (mid-migration) and are skipped.
            errors.append(f"{line} label {exact!r} in generated file not expected from any spec")
    for line in ("sc_goal", "sc_justify"):
        for label in sorted(expected[line] - seen[line]):
            errors.append(f"{line} label {label!r} expected from specs but missing")
    for line, exact, source, arc in occurrences:
        lowered = exact.lower()
        if (
            source != GEN_HSL_REL.as_posix()
            and arc in spec_numbers
            and lowered in expected[line]
            and lowered in in_gen[line]
        ):
            errors.append(
                f"{line} label {exact!r} logged in both hand catalog and generated file; "
                "delete the hand-written branch"
            )
    return errors


def render_labels(specs: list[tuple[str, dict]], spec_id: str) -> str:
    """One-line label inventory for a single arc's catalog section."""
    expected = expected_labels([(n, d) for n, d in specs if d["id"] == spec_id])
    goal = ", ".join(sorted(expected["sc_goal"]))
    justify = ", ".join(sorted(expected["sc_justify"]))
    return f"**Telemetry labels**: `sc_goal`: {goal}; `sc_justify`: {justify}."


def gen_function_names(spec_id: str) -> dict[str, str]:
    """Generated per-arc function names for every mechanical aspect.

    Only set_targets, seed, tick, telemetry, derail and pick aspects exist
    yet; later tickets add any remaining aspects under the same contract.
    """
    return {
        "set_targets": f"gen_{spec_id}_set_targets",
        "seed": f"gen_{spec_id}_seed",
        "tick": f"gen_{spec_id}_tick",
        "telemetry": f"gen_{spec_id}_telemetry",
        "derail": f"gen_{spec_id}_derail",
        "pin": f"gen_{spec_id}_pin",
        "eligible": f"gen_{spec_id}_eligible",
        "pick_log": f"gen_{spec_id}_pick_log",
        "roll_variant": f"gen_{spec_id}_roll_variant",
        "log_variant": f"gen_{spec_id}_log_variant",
    }


def render_peak_gate(names: dict[str, str], number: int, aggressor: str,
                     data: dict, peak_month: int, peak_func: str) -> list[str]:
    """Peak rung gated on the live path tail.

    The rung waits in crises until the AI completes the last focus of the live
    variant's path, then falls back to a threshold (peak + 12 months). Only
    completed focuses count: a bypassed tail stalls to the fallback. There is no
    human-aggressor arm, because the pick never draws a human aggressor
    (docs/adr/0009).
    """
    out = [
        f"  elif global.sandbox_scenario == {number} and global.sandbox_scenario_phase == 1 and global.sandbox_scenario_arc_months >= {peak_month}:",
    ]
    keys = sorted(data["targets"])
    for i, variant in enumerate(keys):
        tail = path_tail(data, variant)
        out.append(f"    if global.sandbox_target_variant == {i}:" if i == 0
                   else f"    elif global.sandbox_target_variant == {i}:" if i < len(keys) - 1
                   else "    else:")
        out.append(f"      {aggressor}:")
        out.append(f"        if has_completed_focus({tail}):")
        out.extend(_advance_peak(number, peak_func))
        out.append(f"        elif global.sandbox_scenario_arc_months >= {peak_month + 12}:")
        out.extend(_advance_peak(number, peak_func))
    return out


def _advance_peak(number: int, peak_func: str) -> list[str]:
    """Phase advance plus peak content, nested one level deeper than usual."""
    return [
        "          global.&sandbox_scenario_phase = 2",
        "          $sandbox_log_sc(sc_phase, peak)",
        f"          {peak_func}()",
    ]


def render_roll_variant(names: dict[str, str], number: int, data: dict) -> list[str]:
    """Variant roll over the spec's declared keys (any count).

    No war filter here: eligibility already refuses an arc whose aggressor is at
    war with ANY declared target of any variant (issue 04), so every variant of a
    drawable arc is unpressed by construction. Filtering again would be dead
    code that silently diverges from the eligibility rule.
    """
    keys = sorted(data["targets"])
    last = len(keys) - 1
    out = [
        f"{names['roll_variant']}():",
        f"  if global.sandbox_scenario == {number}:",
    ]
    if last:
        # Ticket 114: a pinned arc rolled the first key in every logged start,
        # and there this was the first random number of its event. The rolls
        # before it are thrown away; the log keeps their raw values.
        out.extend(f"    roll_probe_{i} = randi(0, 99)" for i in (1, 2, 3))
    out.append(f"    variant_roll = randi(0, {last})")
    if last:
        out.append("    $sandbox_log_sc_rolls()")
    for i, variant in enumerate(keys):
        out.append(f"    if variant_roll == {i}:" if i == 0
                   else f"    elif variant_roll == {i}:" if i < last
                   else "    else:")
        out.append(f"      global.&sandbox_target_variant = {i}")
    return out


def render_log_variant(names: dict[str, str], number: int, data: dict) -> list[str]:
    """Variant line for every declared key."""
    keys = sorted(data["targets"])
    out = [f"{names['log_variant']}():"]
    for i, variant in enumerate(keys):
        out.append(f"  if global.sandbox_scenario == {number} and global.sandbox_target_variant == {i}:" if i == 0
                   else f"  elif global.sandbox_scenario == {number} and global.sandbox_target_variant == {i}:")
        out.append(f"    $sandbox_log_sc(sc_variant, {variant})")
    return out


def render_telemetry(number: int, aggressor: str, targets: dict[str, list[str]]) -> list[str]:
    """Monthly s7 sampling for one arc: power per live actor, goal and
    justify lines per declared pair, both label directions where the
    convention requires. Mirrors the hand-written shape it replaces."""
    agg = aggressor
    out = []
    keys = sorted(targets)
    for i, variant in enumerate(keys):
        out.append(
            f"  if global.sandbox_target_variant == {i}:"
            if i == 0
            else f"  elif global.sandbox_target_variant == {i}:"
            if i < len(keys) - 1
            else "  else:"
        )
        out += [
            f"    {agg}:",
            "      sc_div = num_divisions",
            "      sc_fab = num_of_factories",
            "      $sandbox_log_sc_power()",
        ]
        for tgt in targets[variant]:
            out += [
                f"    if country_exists({tgt}):",
                f"      {tgt}:",
                "        sc_div = num_divisions",
                "        sc_fab = num_of_factories",
                "        $sandbox_log_sc_power()",
                f"        if has_wargoal_against({agg}) or is_justifying_wargoal_against({agg}):",
                f"          $sandbox_log_sc(sc_goal, {tgt.lower()}_on_{agg.lower()})",
            ]
        out.append(f"    {agg}:")
        for tgt in targets[variant]:
            out += [
                f"      if has_wargoal_against({tgt}) or is_justifying_wargoal_against({tgt}):",
                f"        $sandbox_log_sc(sc_goal, {agg.lower()}_on_{tgt.lower()})",
                f"      if is_justifying_wargoal_against({tgt}):",
                f"        $sandbox_log_sc(sc_justify, {agg.lower()}_on_{tgt.lower()})",
            ]
    return out


def _capitulated(aggressor: str) -> str:
    """The capitulated-aggressor test of both the derail and the pool gate, so
    a drawn arc cannot derail on a test the draw did not make.
    """
    return f"{aggressor}->has_capitulated()"


def render_derail(number: int, aggressor: str, targets: dict[str, list[str]], gate: dict | None = None,
                  key: str | None = None, tree: Tree | None = None,
                  paths: list | None = None) -> list[str]:
    """Gone, capitulated and subject derail arms for one arc, then the
    per-variant target arms. The capitulated arm also reads
    global.sandbox_scenario_capitulated, which the mod's on_capitulation hook
    sets for a defeat whose peace can come before the tick. A hold gate (gate.hold_ideology) prepends the regime-hold
    block: while the aggressor is not yet on the required ideology the arc
    clock stays at zero and a held-month counter runs; past
    gate.hold_max_months the arc parks with gate.hold_reason. The block lives
    here, not in the tick, so the park fires inside the derail pass and a
    repick still triggers.

    A held arc does not wait that long when the government cannot come any more
    (`path_closed`): before the arc has had the government, when `hold_focus`
    is closed or `hold_lost` is true; once it has had it and lost it, when the
    path of the live variant is closed anywhere. An arc that has lost its
    government also ends when `hold_focus` is completed, since that focus cannot
    bring it a second time; while the aggressor is in a civil war this last test
    waits, and it runs again at every tick.

    A support hold (gate.hold_support) differs: it holds only in smolder and
    ends for good once the support is above gate.hold_support_min or the gate
    focus is completed, latched in global.sandbox_scenario_hold_passed. While it
    holds, the month the tick has just added is taken back, so the clock stands
    still where it was."""
    agg = aggressor
    gone = f"{agg.lower()}_gone"
    capitulated = f"{agg.lower()}_capitulated"
    defeated = f"{_capitulated(agg)} or global.sandbox_scenario_capitulated == 1"
    chain = [
        f"  if not country_exists({agg}):",
        "    global.&sandbox_scenario_phase = 3",
        f"    $sandbox_log_sc(sc_derail, {gone})",
        f"    $sandbox_log_sc(sc_end, {gone})",
        f"  elif {defeated}:",
        "    global.&sandbox_scenario_phase = 3",
        f"    $sandbox_log_sc(sc_derail, {capitulated})",
        f"    $sandbox_log_sc(sc_end, {capitulated})",
        f"  elif {agg}->is_subject():",
        "    global.&sandbox_scenario_phase = 3",
        f"    $sandbox_log_sc(sc_derail, {agg.lower()}_subject)",
        f"    $sandbox_log_sc(sc_end, {agg.lower()}_subject)",
    ]
    lost_arms, chain = chain, []
    dkeys = sorted(targets)
    for i, variant in enumerate(dkeys):
        chain.append(f"    if global.sandbox_target_variant == {i}:" if i == 0
                     else f"    elif global.sandbox_target_variant == {i}:" if i < len(dkeys) - 1
                     else "    else:")
        chain.append(f"      $sandbox_check_targets_derail{len(targets[variant])}({agg}, {', '.join(targets[variant])})")
    if not has_hold(gate):
        return lost_arms + ["  else:"] + chain
    after_hold = ["  if global.sandbox_scenario_phase < 3:"] + chain
    cap, reason = gate["hold_max_months"], gate["hold_reason"]
    hold = gate.get("hold_ideology")
    if not hold:
        out = [
            "  if global.sandbox_scenario_phase == 0 and global.sandbox_scenario_hold_passed == 0"
            f" and country_exists({agg}):",
            f"    if {agg}->{hold_passed_name(key)}():",
            "      global.&sandbox_scenario_hold_passed = 1",
            "      global.&sandbox_scenario_hold_months = 0",
            "    else:",
            "      global.&sandbox_scenario_hold_months += 1",
            "      global.&sandbox_scenario_arc_months -= 1",
            f"      if global.sandbox_scenario_hold_months >= {cap}:",
            "        global.&sandbox_scenario_phase = 3",
            f"        $sandbox_log_sc(sc_derail, {reason})",
            f"        $sandbox_log_sc(sc_end, {reason})",
        ]
        return lost_arms + out + after_hold
    out = [
        f"  if global.sandbox_scenario_phase < 3 and country_exists({agg}) and not {agg}->has_government({hold}):",
        "    global.&sandbox_scenario_hold_months += 1",
        "    global.&sandbox_scenario_arc_months = 0",
    ]
    brings, variants = hold_closed_sets({"gate": gate, "targets": targets, "paths": paths or []},
                                        tree or {}) if key else ([], {})
    lost = gate.get("hold_lost")
    ends: list[str] = []
    if brings or lost:
        ends.append(f"global.sandbox_scenario_had_government == 0 and {agg}->{government_closed_name(key)}()")
    for variant in variants:
        ends.append(f"global.sandbox_scenario_had_government == 1 and global.sandbox_target_variant == {dkeys.index(variant)}"
                    f" and {agg}->{variant_closed_name(key, variant)}()")
    if key and "hold_focus" in gate:
        ends.append(f"global.sandbox_scenario_had_government == 1 and {agg}->has_completed_focus({gate['hold_focus']})"
                    f" and not {agg}->sandbox_in_civil_war()")
    for i, condition in enumerate(ends):
        out += [
            f"    {'if' if i == 0 else 'elif'} {condition}:",
            "      global.&sandbox_scenario_phase = 3",
            "      $sandbox_log_sc(sc_derail, path_closed)",
            "      $sandbox_log_sc(sc_end, path_closed)",
        ]
    out += [
        f"    if global.sandbox_scenario_phase < 3 and global.sandbox_scenario_hold_months >= {cap}:",
        "      global.&sandbox_scenario_phase = 3",
        f"      $sandbox_log_sc(sc_derail, {reason})",
        f"      $sandbox_log_sc(sc_end, {reason})",
        "  elif global.sandbox_scenario_phase < 3:",
        "    global.&sandbox_scenario_hold_months = 0",
        f"    if country_exists({agg}):",
        "      global.&sandbox_scenario_had_government = 1",
    ]
    return lost_arms + out + after_hold


def _unless_targets_dead(aggressor: str, key: str, targets: dict[str, list[str]], add: str) -> list[str]:
    """Wrap the pool entry in the dead-target test, one count per variant.

    Every variant is tested because the variant is rolled after the arc is
    drawn. What counts as dead lives in sandbox_count_dead_target() (core
    common/macros.hml), which the derail arms use too.
    """
    out = ["sandbox_variant_dead = 0"]
    for variant in sorted(targets):
        out.append("sandbox_dead_targets = 0")
        out += [f"$sandbox_count_dead_target({aggressor}, {t})" for t in targets[variant]]
        out += [f"if sandbox_dead_targets == {len(targets[variant])}:",
                "  sandbox_variant_dead = 1"]
    return out + [
        "if sandbox_variant_dead == 1:",
        f"  $sandbox_log_sc(sc_skip_targets, {key})",
        "else:",
        f"  {add}",
    ]


def render_pick(names: dict[str, str], number: int, aggressor: str, key: str,
                targets: dict[str, list[str]] | None = None,
                has_dlc: list[str] | None = None,
                has_dlc_any: list[str] | None = None,
                path_gate: bool = False,
                skip_if: str | None = None,
                skip_reasons: dict[str, str] | None = None,
                tree: str | None = None) -> list[str]:
    """Pin branch, eligibility entry and pick log for one arc. Three small
    functions because the hand dispatcher hosts them at three positions.

    With `path_gate` set, an arc that passes the three parts below is still
    skipped when its path is closed (CONTEXT.md, "Closed path"), and the skip
    is logged as `sc_skip`. `skip_if` names a hand-written scripted trigger of
    the spec that skips the arc the same way. Both tests sit inside the outer
    `if` because they run in the aggressor's scope, which must exist.

    `tree` is the id of the focus tree the paths run in. An aggressor that has
    another tree loaded (another DLC or game rule chose it) can take no focus
    of the path: the arc is skipped and logged as `sc_skip_tree`, before the
    closed path test, which reads focuses of that tree.

    An arc still in after that is skipped, and logged as `sc_skip_targets`,
    when the target derail of any variant would fire at once. An arc already
    out for another reason logs no such line.

    A capitulated aggressor is skipped before both, and logged as
    `sc_skip_capitulated`: the derail would fire on the next tick.

    A subject is skipped next, and logged as `sc_skip_subject`: it does not
    choose its own wars, and the derail ends a live arc for the same reason.

    An aggressor in a civil war is skipped next, and logged as
    `sc_skip_civil_war`. sandbox_in_civil_war() also knows the war the mod
    marks (docs/adr/0019) and a protracted one (docs/adr/0016). The test runs
    at the draw only, so a civil war the arc itself leads to is not touched.

    `skip_reasons` maps a label to a hand-written scripted trigger that needs
    its own log line, `sc_skip_<label>`. They are tested in the spec's order,
    after the capitulation, the subject test and the civil war and before
    everything else.

    Eligibility has three parts:

    * the aggressor exists and is run by the AI - the director's levers all act
      on AI countries, so a human aggressor would be an arc nobody drives
      (docs/adr/0009);
    * the aggressor is not already at war with ANY declared target, across every
      variant of the arc (issue 04). Strict, not per variant: an arc that is
      already at war with one of its declared enemies has lost the ladder for
      that enemy, and the director would rather skip the arc than hand the
      session a war it did not ignite;
    * every DLC in the spec's optional `has_dlc` list is owned (ADR-0014): a
      DLC-gated arc is excluded from the pool when any required DLC is absent,
      so each declared name chains onto the same `if` line as
      `and has_dlc("<name>")`. Absence or an empty list leaves the condition
      unchanged. The optional `has_dlc_any` list is the any-of counterpart
      for trees vanilla unlocks under alternative DLCs: at least one listed
      DLC must be owned, chained as
      `(has_dlc("<a>") or has_dlc("<b>"))` on the same line (a single entry
      needs no group).

    The war tests are chained with `and` on the `if` line rather than written as
    separate body lines. HSL compiles a body-level bare condition (including
    `NOT:`) OUTSIDE the `limit` block, where it is evaluated as a standalone
    expression and does not gate the entry at all.
    """
    # Union of every declared target across variants, order preserved, no dupes.
    seen: list[str] = []
    for targets_of_variant in (targets or {}).values():
        for target in targets_of_variant:
            if target not in seen:
                seen.append(target)

    gate = f"country_exists({aggressor}) and {aggressor}->is_ai(yes)"
    for target in seen:
        gate += f" and not {aggressor}->has_war_with({target})"
    for dlc in has_dlc or []:
        gate += f' and has_dlc("{dlc}")'
    if has_dlc_any:
        if len(has_dlc_any) == 1:
            gate += f' and has_dlc("{has_dlc_any[0]}")'
        else:
            gate += " and (" + " or ".join(f'has_dlc("{d}")' for d in has_dlc_any) + ")"

    add = [f"eligible[].add({number})"]
    if targets:
        add = _unless_targets_dead(aggressor, key, targets, add[0])
    skips = [path_gate_name(key)] if path_gate else []
    if skip_if:
        skips.append(skip_if)
    branches: list[tuple[str, str]] = []
    if tree:
        branches.append((f"not {aggressor}->has_focus_tree({tree})", "sc_skip_tree"))
    if skips:
        branches.append((" or ".join(f"{aggressor}->{t}()" for t in skips), "sc_skip"))
    if branches:
        chain: list[str] = []
        for condition, label in branches:
            chain += [f"{'elif' if chain else 'if'} {condition}:", f"  $sandbox_log_sc({label}, {key})"]
        add = [*chain, "else:", *(f"  {line}" for line in add)]
    first = [f"if {_capitulated(aggressor)}:", f"  $sandbox_log_sc(sc_skip_capitulated, {key})",
             f"elif {aggressor}->is_subject():", f"  $sandbox_log_sc(sc_skip_subject, {key})",
             f"elif {aggressor}->sandbox_in_civil_war():", f"  $sandbox_log_sc(sc_skip_civil_war, {key})"]
    for label, trigger in (skip_reasons or {}).items():
        first += [f"elif {aggressor}->{trigger}():", f"  $sandbox_log_sc(sc_skip_{label}, {key})"]
    add = [*first, "else:", *(f"  {line}" for line in add)]

    return [
        f"{names['pin']}():",
        f"  if sandbox_scenario_pin_is_{key}():",
        "    global.&sandbox_scenario_pin = 1",
        f"    global.&sandbox_scenario = {number}",
        "",
        f"{names['eligible']}():",
        f"  if {gate}:",
        *(f"    {line}" for line in add),
        "",
        f"{names['pick_log']}():",
        f"  if global.sandbox_scenario == {number}:",
        f"    $sandbox_log_sc(sc_pick, {key})",
        "",
    ]


def render_joiners(data: dict) -> list[str]:
    """Generated join-selection function for one arc (docs/adr/0005).

    Sets the per-call join-filter globals from the spec's `require`, scores the
    shared candidate pool, and fires the arc's invite event at the top-n
    candidates with a positive score, then clears the flags. Named
    `sandbox_select_<key>_joiners` so the hand-written peak function calls it
    unchanged.
    """
    key = data["key"]
    joiners = data["joiners"]
    n = joiners["n"]
    invite = joiners["invite_event"]
    require = joiners.get("require", [])
    out = [f"sandbox_select_{key}_joiners():"]
    out.append(f"  global.&scenario_join_same_ideology = {1 if 'same_ideology' in require else 0}")
    out.append(f"  global.&scenario_join_same_continent = {1 if 'same_continent' in require else 0}")
    out.append("  sandbox_snapshot_join_industry()")
    out.append("  get_sorted_scored_countries(scenario_join_scorer, scenario_join_candidates[], scenario_join_scores[])")
    for i in range(n):
        out.append(f"  if scenario_join_scores[{i}] > 0:")
        out.append(f"    var:scenario_join_candidates[{i}]:")
        out.append("      country_event:")
        out.append(f"        id({invite})")
        out.append("      $sandbox_log_sc(sc_offer, invited)")
    out.append("  global.&scenario_join_same_ideology = 0")
    out.append("  global.&scenario_join_same_continent = 0")
    return out


def civil_war_max_months(data: dict) -> int:
    """Per-arc civil-war derail cap (ADR-0014): gate.civil_war_max_months
    when declared (validated >= 12), else the default 12."""
    gate = data.get("gate")
    if isinstance(gate, dict):
        v = gate.get("civil_war_max_months")
        if isinstance(v, int) and not isinstance(v, bool) and v >= 12:
            return v
    return 12


def render_gen_hsl(specs: list[tuple[str, dict]], trees: dict[str, Tree] | None = None,
                   tree_ids: dict[str, str] | None = None) -> str:
    """Generated mechanics sibling: per-arc functions derived from specs.

    Only specs with a number are emitted (a draft without a number cannot be
    wired into the dispatcher). The tick branch is emitted only when the spec
    declares both ladder content functions; aspects beyond
    set_targets/seed/tick/telemetry arrive in later tickets.
    """
    out = [
        "# Generated from docs/scenarios/*.toml by core/tools/build_scenario_catalog.py -",
        "# do not edit by hand. Hand-written code lives in 99_sandbox_scenarios.hsl.",
        "",
    ]
    for name, data in sorted(specs, key=lambda nd: (nd[1].get("number") or 0, nd[0])):
        number = data.get("number")
        if not isinstance(number, int) or isinstance(number, bool):
            continue
        agg = data["aggressor"]
        names = gen_function_names(data["id"])
        out.append(f"{names['set_targets']}():")
        tkeys = sorted(data["targets"])
        for i, variant in enumerate(tkeys):
            out.append(f"  if global.sandbox_target_variant == {i}:" if i == 0
                       else f"  elif global.sandbox_target_variant == {i}:" if i < len(tkeys) - 1
                       else "  else:")
            for tgt in data["targets"][variant]:
                out.append(f"    global.&sandbox_targets[].add({tgt})")
        out.append("")
        out.append(f"{names['seed']}():")
        # Stamp the civil-war cap on every seed (declared or the 12-month
        # default) so a repick never inherits the previous arc's value;
        # the derail macro reads this global (ADR-0014).
        out.append(f"  global.&sandbox_scenario_civil_war_max_months = {civil_war_max_months(data)}")
        out.append(f"  {agg}:")
        grant = grant_of(data)
        for flag in grant[0] if grant is not None else []:
            out.append(f"    if not has_country_flag({flag}):")
            out.append(f"      set_country_flag({flag})")
            out.append(f"      set_country_flag({granted_marker(flag)})")
        out.append("    sandbox_seed_from_targets()")
        out.append("")
        ladder = data.get("ladder") or {}
        crises_func, peak_func = ladder.get("crises_func"), ladder.get("peak_func")
        if isinstance(crises_func, str) and isinstance(peak_func, str):
            cm, pm = ladder["crises_at_month"], ladder["peak_at_month"]
            out.append(f"{names['tick']}():")
            out.append(f"  if global.sandbox_scenario == {number} and global.sandbox_scenario_phase == 0 and global.sandbox_scenario_arc_months >= {cm}:")
            out.append("    global.&sandbox_scenario_phase = 1")
            out.append("    $sandbox_log_sc(sc_phase, crises)")
            out.append(f"    {crises_func}()")
            out.extend(render_peak_gate(names, number, agg, data, pm, peak_func))
            out.append("")
        out.extend(render_roll_variant(names, number, data))
        out.append("")
        out.extend(render_log_variant(names, number, data))
        out.append("")
        out.append(f"{names['telemetry']}():")
        out.extend(render_telemetry(number, agg, data["targets"]))
        out.append("")
        out.append(f"{names['derail']}():")
        out.extend(render_derail(number, agg, data["targets"], data.get("gate"), data.get("key"),
                                 (trees or {}).get(agg), data.get("paths")))
        out.append("")
        key = data.get("key", None)
        if isinstance(key, str):
            out.extend(render_pick(names, number, agg, key, data.get("targets"),
                                   data.get("has_dlc"), data.get("has_dlc_any"),
                                   bool(trees and arc_closing_sets(data, trees[agg])),
                                   data.get("skip_if"), data.get("skip_reasons"),
                                   (tree_ids or {}).get(agg)))
            out.append("")
            if isinstance(data.get("joiners"), dict) and data["joiners"].get("invite_event"):
                out.extend(render_joiners(data))
                out.append("")
    out.extend(render_grant_release(specs))
    return "\n".join(out).rstrip() + "\n"


def stale_graph_errors(mod_dir: Path, specs: list[tuple[str, dict]],
                       trees: dict[str, Tree]) -> list[str]:
    """Fail when an aggressor's focus graph differs from its compiled tree in
    focus ids, prerequisite pairs or mutually exclusive pairs."""
    stems = tree_stems(specs)
    errors = []
    for agg, tree in sorted(trees.items()):
        graph = graph_path_for(mod_dir, agg, stems.get(agg))
        if not graph.is_file():
            continue
        ids = set(graph_nodes(graph.read_text(encoding="utf-8", errors="replace")).values())
        prereq, excl = load_graph(graph)
        compared = (
            ("focus", set(tree), ids),
            ("prerequisite",
             {f"{p} -> {f}" for f, (groups, _, _) in tree.items() for g in groups for p in g if p in tree},
             {f"{p} -> {f}" for f, parents in prereq.items() for p in parents}),
            ("mutual exclusion",
             {" x ".join(sorted((f, m))) for f, (_, mutex, _) in tree.items() for m in mutex if m in tree},
             {" x ".join(pair) for pair in excl}),
        )
        diffs = [f"{side} {kind} {item}"
                 for kind, in_tree, in_graph in compared
                 for side, items in (("missing", in_tree - in_graph), ("extra", in_graph - in_tree))
                 for item in sorted(items)]
        if diffs:
            more = f" and {len(diffs) - 3} more" if len(diffs) > 3 else ""
            errors.append(
                f"stale focus graph for {agg}: export focus graphs first "
                f"({graph.name} differs from the compiled tree: {', '.join(diffs[:3])}{more})"
            )
    return errors


def is_wired(data: dict) -> bool:
    """True when the spec's number is set (it matches a code dispatcher arc).
    A spec with no number is authoring-only: it prints in the catalog but no
    boosts, suppress or joiners reach the mod."""
    n = data.get("number")
    return isinstance(n, int) and not isinstance(n, bool)


def multi_arc_aggressors(specs: list[tuple[str, dict]]) -> set[str]:
    """Aggressors carrying more than one wired arc. Their splices are
    arc-scoped so the arcs never cross-talk (ADR-0014 multi-arc pool)."""
    nums: dict[str, set[int]] = {}
    for _, data in specs:
        if is_wired(data):
            nums.setdefault(data["aggressor"], set()).add(data["number"])
    return {agg for agg, ns in nums.items() if len(ns) > 1}


def expected_boosts(mod_dir: Path, specs: list[tuple[str, dict]]) -> tuple[dict[str, dict[str, list[tuple[int, frozenset | None, tuple[str, ...]]]]], list[str]]:
    """Aggressor -> focus -> [(arc number, variant gate, after gate)].

    The variant gate holds numeric variant ids, not the keys of the spec.

    Arc number 0 is the legacy unscoped entry for single-arc aggressors;
    multi-arc aggressors carry real numbers and the splicer emits the
    arc-scoped macro forms."""
    errors: list[str] = []
    graphs: dict[str, tuple[dict, set]] = {}
    for _, data in specs:
        if not is_wired(data):
            continue
        agg = data["aggressor"]
        if agg not in graphs:
            graph = graph_path_for(mod_dir, agg, stem_for(agg, data))
            if not graph.is_file():
                errors.append(f"no focus graph for aggressor {agg}")
                continue
            graphs[agg] = load_graph(graph)
    multi = multi_arc_aggressors(specs)
    out: dict[str, dict[str, list[tuple[int, frozenset | None, tuple[str, ...]]]]] = {}
    for _, data in specs:
        if not is_wired(data):
            continue
        agg = data["aggressor"]
        if agg not in graphs:
            continue
        prereq, excl = graphs[agg]
        plan, plan_errors = boost_plan(data, prereq, excl)
        errors.extend(plan_errors)
        number = data["number"] if agg in multi else 0
        merged = out.setdefault(agg, {})
        for fid, (variant, after) in plan.items():
            if variant is not None:
                variant = frozenset(vidx(data, v) for v in variant)
            merged.setdefault(fid, []).append((number, variant, after))
    for merged in out.values():
        for entries in merged.values():
            entries.sort(key=lambda e: e[0])
    # A focus suppressed by an arc is never boosted by that same arc:
    # suppressing an OR alternative is legal because the path reaches its
    # goal through the other branch. The closure is author-trusted;
    # suppressing a path's key focus is still rejected by validate_spec.
    # Cross-arc suppress/boost pairs survive as scoped entries on both
    # sides (multi-arc aggressors only).
    for agg, supmap in expected_suppress(specs).items():
        merged = out.get(agg)
        if not merged:
            continue
        for fid, arcs in supmap.items():
            entries = merged.get(fid)
            if not entries:
                continue
            kept = [e for e in entries if e[0] not in arcs]
            if kept:
                merged[fid] = kept
            else:
                del merged[fid]
    return out, errors


def needed_focuses(tree: Tree, keys: list[str], closed: set[str] = frozenset()) -> set[str]:
    """Focuses a path cannot be walked without, read from the compiled tree.

    The path focuses and their single prerequisites are needed. An OR group
    that they do not meet needs every alternative that can still be taken
    next to them, unless a narrower needed group meets it anyway. A focus in
    `closed` (suppressed for the arc) is no alternative.
    """
    def groups(focus: str) -> list[list[str]]:
        return tree.get(focus, ([], [], []))[0]

    def singles(seeds: list[str]) -> set[str]:
        found, todo = set(seeds), list(seeds)
        while todo:
            for group in groups(todo.pop()):
                if len(group) == 1 and group[0] not in found:
                    found.add(group[0])
                    todo.append(group[0])
        return found

    hard = singles(keys)

    def requires(focus: str, other: str, seen: set[str]) -> bool:
        if focus in seen:
            return False
        seen.add(focus)
        return any(len(g) == 1 and (g[0] == other or requires(g[0], other, seen)) for g in groups(focus))

    def feasible(focus: str, seen: frozenset) -> bool:
        if focus in seen or focus in closed or set(tree.get(focus, ([], [], []))[1]) & hard:
            return False
        return all(any(m in hard or feasible(m, seen | {focus}) for m in g) for g in groups(focus))

    need, todo = set(hard), sorted(hard)
    while todo:
        focus = todo.pop()
        for group in groups(focus):
            if len(group) == 1:
                alternatives = group
            elif any(m in hard and not requires(m, focus, set()) for m in group):
                continue
            elif any(set(narrow) < set(group) and not requires(other, focus, set())
                     for other in hard for narrow in groups(other) if len(narrow) > 1):
                continue
            else:
                alternatives = [m for m in group if m in hard or feasible(m, frozenset())]
            for m in alternatives:
                if m not in need:
                    need.add(m)
                    todo.append(m)
    return need


def expected_unfactored(specs: list[tuple[str, dict]], trees: dict[str, Tree]) -> dict[str, dict[str, list[tuple[int, frozenset | None]]]]:
    """Aggressor -> focus -> [(arc number, variant ids or None for all)].

    While the aggressor drives that arc, a needed focus loses the crossroad and
    the MIC factor (ticket 111).
    """
    suppressed = expected_suppress(specs)
    out: dict[str, dict[str, list[tuple[int, frozenset | None]]]] = {}
    for _, data in specs:
        agg = data.get("aggressor")
        if not is_wired(data) or agg not in trees:
            continue
        closed = {fid for fid, arcs in suppressed.get(agg, {}).items() if {0, data["number"]} & set(arcs)}
        uses: dict[str, set[str]] = {}
        for variants, focuses, _after in path_entries(data):
            for fid in needed_focuses(trees[agg], focuses, closed):
                uses.setdefault(fid, set()).update(variants)
        for fid, vs in uses.items():
            only = None if vs >= set(variant_keys(data)) else frozenset(vidx(data, v) for v in vs)
            out.setdefault(agg, {}).setdefault(fid, []).append((data["number"], only))
    for merged in out.values():
        for entries in merged.values():
            entries.sort(key=lambda e: e[0])
    return out


FACTOR_RE = re.compile(
    r"^([ \t]+)(\$(?:crossroad_modifier\(\d+\)|ai_mic_modifier\(\))\n)"
    r"(?:\1(?:\$unless_drives_arc(?:_variant)?\([^)\n]*\)|sandbox_sau_drives_arabian_arc\(no\))\n)*",
    re.M)


def converge_factor_conditions(text: str, wanted: dict[str, list[tuple[int, frozenset | None]]]) -> str:
    """Give each crossroad and MIC factor of a focus exactly its arc conditions."""
    head = split_include_blocks(text)
    if not head:
        return text
    out = [text[:head[0][1]]]
    for fid, start, end in head:
        lines = []
        for number, variants in wanted.get(fid, []):
            if variants is None:
                lines.append(f"$unless_drives_arc({number})")
            else:
                lines.extend(f"$unless_drives_arc_variant({number}, {v})" for v in sorted(variants))
        out.append(FACTOR_RE.sub(
            lambda m: m[1] + m[2] + "".join(f"{m[1]}{line}\n" for line in lines), text[start:end]))
    return "".join(out)


def expected_suppress(specs: list[tuple[str, dict]]) -> dict[str, dict[str, list[int]]]:
    """Aggressor -> focus id -> owning arc numbers whose AI pick it closes
    (issue 33). Number 0 is the legacy unscoped form for single-arc
    aggressors; multi-arc aggressors carry real arc numbers."""
    multi = multi_arc_aggressors(specs)
    out: dict[str, dict[str, list[int]]] = {}
    for _, data in specs:
        if not is_wired(data):
            continue
        agg = data["aggressor"]
        sup = data.get("suppress", [])
        if not isinstance(sup, list):
            continue
        number = data["number"] if agg in multi else 0
        per_focus = out.setdefault(agg, {})
        for fid in sup:
            if not isinstance(fid, str):
                continue
            arcs = per_focus.setdefault(fid, [])
            if number not in arcs:
                arcs.append(number)
    for per_focus in out.values():
        for arcs in per_focus.values():
            arcs.sort()
    return out


SET_TARGETS_HEAD_RE = re.compile(r"^sandbox_set_targets\(\):$")
FUNC_RE = re.compile(r"^([A-Za-z_0-9]+)\(\):$")
ARC_GUARD_RE = re.compile(r"^\s*(?:if|elif) global\.sandbox_scenario == (\d+):\s*$")


def code_arc_numbers(hsl_text: str) -> set[int]:
    """Arc numbers the code dispatcher knows, read from sandbox_set_targets."""
    lines = hsl_text.splitlines()
    start = next((i for i, l in enumerate(lines) if SET_TARGETS_HEAD_RE.match(l)), None)
    if start is None:
        return set()
    out: set[int] = set()
    for line in lines[start + 1:]:
        if FUNC_RE.match(line):
            break
        m = ARC_GUARD_RE.match(line)
        if m:
            out.add(int(m.group(1)))
    return out


def coverage(mod_dir: Path, specs: list[tuple[str, dict]]) -> list[str]:
    """Compare spec numbers against the code dispatcher.

    A spec number the code does not know is an error. Arcs the code knows
    without a spec (the disabled 5-6) are noted for context; they no longer
    relax the splice, so an out-of-plan boost fails like any other (issue 30).
    """
    hsl_path = mod_dir / SCENARIO_HSL_REL
    if not hsl_path.is_file():
        return [f"missing scenario catalog ({SCENARIO_HSL_REL.as_posix()})"]
    code = code_arc_numbers(hsl_path.read_text(encoding="utf-8", errors="replace"))
    spec_numbers = {d["number"] for _, d in specs if isinstance(d.get("number"), int)}
    errors = [f"spec {n}: number {num} matches no arc in the code dispatcher"
              for n, d in specs
              for num in [d.get("number")]
              if isinstance(num, int) and num not in code]
    missing = sorted(code - spec_numbers)
    if missing:
        print(f"note: arcs without specs (not splice-checked): {missing}")
    return errors


OFFER_RE = re.compile(r"\beligible\[\]\.add\((\d+)\)")


def offer_errors(mod_dir: Path, specs: list[tuple[str, dict]]) -> list[str]:
    """A hand-written `eligible[].add(N)` must name a numbered spec.

    Without one the arc has no generated targets, ladder or derail, so drawing
    it parks the director for the rest of the session.
    """
    hsl_path = mod_dir / SCENARIO_HSL_REL
    if not hsl_path.is_file():
        return []  # coverage() reports the missing catalog
    numbers = {d["number"] for _, d in specs if is_wired(d)}
    lines = hsl_path.read_text(encoding="utf-8", errors="replace").splitlines()
    return [f"{SCENARIO_HSL_REL.as_posix()}:{lineno}: offers arc {num}, which no spec with a number declares"
            for lineno, line in enumerate(lines, 1)
            for num in OFFER_RE.findall(line.split("#", 1)[0])
            if int(num) not in numbers]


def load_trees(mod_dir: Path, specs: list[tuple[str, dict]],
               stems: dict[str, str]) -> tuple[dict[str, Tree], list[str]]:
    """Compiled focus tree per aggressor."""
    trees: dict[str, Tree] = {}
    errors: list[str] = []
    for agg in sorted({d["aggressor"] for _, d in specs}):
        path = tree_path_for(mod_dir, agg, stems.get(agg))
        if not path.is_file():
            errors.append(f"no compiled focus tree for aggressor {agg} ({path.name}); compile the mod first")
            continue
        trees[agg] = load_tree(path)
    return trees, errors


def skip_trigger_errors(mod_dir: Path, specs: list[tuple[str, dict]]) -> list[str]:
    """A spec's `skip_if`, `skip_reasons` and `gate.hold_lost` must name
    scripted triggers of the mod: the compiler would not notice a missing one."""
    wanted = [(name, "skip_if", data["skip_if"]) for name, data in specs if isinstance(data.get("skip_if"), str)]
    wanted += [(name, "skip_reasons", trigger) for name, data in specs
               if isinstance(data.get("skip_reasons"), dict)
               for trigger in data["skip_reasons"].values() if isinstance(trigger, str)]
    wanted += [(name, "gate.hold_lost", data["gate"]["hold_lost"]) for name, data in specs
               if isinstance(data.get("gate"), dict) and isinstance(data["gate"].get("hold_lost"), str)]
    if not wanted:
        return []
    text = "\n".join(p.read_text(encoding="utf-8", errors="replace")
                     for p in sorted((mod_dir / "common" / "scripted_triggers").glob("*.hsl")))
    return [f"{name}: {field} trigger {trigger!r} is not defined in common/scripted_triggers"
            for name, field, trigger in wanted if not re.search(rf"^{re.escape(trigger)}:", text, re.M)]


def release_hook_errors(mod_dir: Path, specs: list[tuple[str, dict]]) -> list[str]:
    """A granted flag is only taken back if the hand catalog calls the hook."""
    if not render_grant_release(specs):
        return []
    hand = mod_dir / SCENARIO_HSL_REL
    text = hand.read_text(encoding="utf-8", errors="replace") if hand.is_file() else ""
    if f"{RELEASE_FUNC}()" in text:
        return []
    return [f"{SCENARIO_HSL_REL.as_posix()}: a spec has a grant but {RELEASE_FUNC}() is never called"]


def build_mod(mod_dir: Path, vanilla_root: Path | None) -> tuple[int, list[str]]:
    specs, errors = load_all_specs(mod_dir)
    if errors:
        return 0, errors
    count, verrs = validate_against(specs, mod_dir, vanilla_root)
    errors.extend(verrs)
    if errors:
        return count, errors
    stems = tree_stems(specs)
    trees, terrs = load_trees(mod_dir, specs, stems)
    errors.extend(terrs)
    if errors:
        return count, errors
    errors.extend(stale_graph_errors(mod_dir, specs, trees))
    if errors:
        return count, errors
    graphs = {agg: load_graph(graph_path_for(mod_dir, agg, stems.get(agg))) for agg in {d["aggressor"] for _, d in specs}}
    errors.extend(path_contradictions(specs, trees))
    if errors:
        return count, errors
    catalog = render_catalog(specs, graphs)
    (mod_dir / CATALOG_REL).write_text(catalog, encoding="utf-8")
    gen_text = render_gen_hsl(specs, trees, load_tree_ids(mod_dir, specs, stems))
    (mod_dir / GEN_HSL_REL).write_text(gen_text, encoding="utf-8")
    triggers_path = mod_dir / PATH_TRIGGERS_REL
    triggers_path.parent.mkdir(parents=True, exist_ok=True)
    triggers_path.write_text(render_path_triggers(specs, trees), encoding="utf-8")
    restraint_text = render_restraint_hsl(specs)
    restraint_path = mod_dir / RESTRAINT_HSL_REL
    restraint_path.parent.mkdir(parents=True, exist_ok=True)
    restraint_path.write_text(restraint_text, encoding="utf-8")
    expected, gerrs = expected_boosts(mod_dir, specs)
    errors.extend(gerrs)
    suppressed = expected_suppress(specs)
    if errors:
        return count, errors
    cov_errs = (coverage(mod_dir, specs) + offer_errors(mod_dir, specs)
                + release_hook_errors(mod_dir, specs) + skip_trigger_errors(mod_dir, specs))
    errors.extend(cov_errs)
    if errors:
        return count, errors
    unfactored = expected_unfactored(specs, trees)
    changed = 0
    for agg in sorted(set(expected) | set(suppressed) | spec_aggressors(specs)):
        inc = include_path_for(mod_dir, agg, stems.get(agg))
        if not inc.is_file():
            errors.append(f"no include file for aggressor {agg} ({inc.name})")
            continue
        added, removed, serrs = apply_splice_file(inc, expected.get(agg, {}), suppressed.get(agg, {}))
        errors.extend(serrs)
        changed += added + removed
        before = inc.read_text(encoding="utf-8")
        after = converge_factor_conditions(before, unfactored.get(agg, {}))
        if after != before:
            inc.write_text(after, encoding="utf-8")
    return count, errors


def validate_against(specs: list[tuple[str, dict]], mod_dir: Path, vanilla_root: Path | None) -> tuple[int, list[str]]:
    graphs_dir = mod_dir / "docs" / "gdd" / "National Focuses"
    known_tags = vanilla_tags(vanilla_root)
    if known_tags is None:
        print("note: no vanilla registry; target tags checked by shape only", file=sys.stderr)
    errors: list[str] = []
    seen_ids: dict[str, str] = {}
    seen_numbers: dict[int, str] = {}
    seen_trees: dict[str, str] = {}
    for name, data in specs:
        agg = data.get("aggressor")
        if isinstance(agg, str):
            stem = stem_for(agg, data)
            if agg in seen_trees and seen_trees[agg] != stem:
                errors.append(f"{name}: tree {stem!r} conflicts with {seen_trees[agg]!r} already used for {agg} (one tree stem per aggressor per mod)")
            else:
                seen_trees[agg] = stem
        if isinstance(data.get("id"), str):
            if data["id"] in seen_ids:
                errors.append(f"{name}: duplicate spec id {data['id']!r} (also in {seen_ids[data['id']]})")
            else:
                seen_ids[data["id"]] = name + ".toml"
        number = data.get("number", None)
        if isinstance(number, int) and not isinstance(number, bool):
            if number in seen_numbers:
                errors.append(f"{name}: duplicate number {number} (also in {seen_numbers[number]})")
            else:
                seen_numbers[number] = name + ".toml"
        errors.extend(validate_spec(name, data, graphs_dir, known_tags))
    return len(specs), errors


def check_mod(mod_dir: Path, vanilla_root: Path | None) -> tuple[int, list[str]]:
    specs, errors = load_all_specs(mod_dir)
    if errors:
        return 0, errors
    count, verrs = validate_against(specs, mod_dir, vanilla_root)
    errors.extend(verrs)
    if errors:
        return count, errors
    stems = tree_stems(specs)
    trees, terrs = load_trees(mod_dir, specs, stems)
    errors.extend(terrs)
    if errors:
        return count, errors
    errors.extend(stale_graph_errors(mod_dir, specs, trees))
    if errors:
        return count, errors
    graphs = {agg: load_graph(graph_path_for(mod_dir, agg, stems.get(agg))) for agg in {d["aggressor"] for _, d in specs}}
    want_catalog = render_catalog(specs, graphs)
    have_path = mod_dir / CATALOG_REL
    if not have_path.is_file():
        errors.append(f"missing generated catalog ({CATALOG_REL.as_posix()}); run build")
    elif have_path.read_text(encoding="utf-8") != want_catalog:
        errors.append(f"stale generated catalog ({CATALOG_REL.as_posix()}); run build")
    errors.extend(path_contradictions(specs, trees))
    want_triggers = render_path_triggers(specs, trees)
    have_triggers = mod_dir / PATH_TRIGGERS_REL
    if not have_triggers.is_file():
        errors.append(f"missing generated path triggers ({PATH_TRIGGERS_REL.as_posix()}); run build")
    elif have_triggers.read_text(encoding="utf-8") != want_triggers:
        errors.append(f"stale generated path triggers ({PATH_TRIGGERS_REL.as_posix()}); run build")
    want_gen = render_gen_hsl(specs, trees, load_tree_ids(mod_dir, specs, stems))
    have_gen = mod_dir / GEN_HSL_REL
    if not have_gen.is_file():
        errors.append(f"missing generated mechanics ({GEN_HSL_REL.as_posix()}); run build")
    elif have_gen.read_text(encoding="utf-8") != want_gen:
        errors.append(f"stale generated mechanics ({GEN_HSL_REL.as_posix()}); run build")
    errors.extend(war_goal_hold_errors(mod_dir, specs))
    want_restraint = render_restraint_hsl(specs)
    have_restraint = mod_dir / RESTRAINT_HSL_REL
    if not have_restraint.is_file():
        errors.append(f"missing generated restraint ({RESTRAINT_HSL_REL.as_posix()}); run build")
    elif have_restraint.read_text(encoding="utf-8") != want_restraint:
        errors.append(f"stale generated restraint ({RESTRAINT_HSL_REL.as_posix()}); run build")
    expected, gerrs = expected_boosts(mod_dir, specs)
    errors.extend(gerrs)
    suppressed = expected_suppress(specs)
    errors.extend(zero_weight_errors(mod_dir, expected, stems))
    errors.extend(coverage(mod_dir, specs))
    errors.extend(offer_errors(mod_dir, specs))
    errors.extend(release_hook_errors(mod_dir, specs))
    errors.extend(skip_trigger_errors(mod_dir, specs))
    unfactored = expected_unfactored(specs, trees)
    for agg in sorted(set(expected) | set(suppressed) | spec_aggressors(specs)):
        inc = include_path_for(mod_dir, agg, stems.get(agg))
        if not inc.is_file():
            errors.append(f"no include file for aggressor {agg} ({inc.name})")
            continue
        missing, unexpected, serrs = check_splice_file(inc, expected.get(agg, {}), suppressed.get(agg, {}))
        errors.extend(serrs)
        text = inc.read_text(encoding="utf-8")
        if converge_factor_conditions(text, unfactored.get(agg, {})) != text:
            errors.append(f"{inc.name}: a crossroad or MIC factor lacks or has a stale arc condition; run build")
        for fid in sorted(missing):
            errors.append(f"{inc.name}: missing boost on {fid!r}; run build")
        for fid in sorted(unexpected):
            errors.append(f"{inc.name}: unexpected boost/log/suppress on {fid!r}; run build to converge")
    errors.extend(check_labels(mod_dir, specs))
    return count, errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the scenario catalog from arc specs.")
    parser.add_argument("mod_dir", type=Path, help="mod directory holding docs/scenarios/")
    parser.add_argument("--check", action="store_true", help="verify only; write nothing")
    parser.add_argument("--vanilla-root", type=Path, default=DEFAULT_VANILLA,
                        help="vanilla game root for the country-tag registry")
    args = parser.parse_args(argv)
    if args.check:
        count, errors = check_mod(args.mod_dir, args.vanilla_root)
        for e in errors:
            print(f"error: {e}")
        if errors:
            print(f"{count} spec(s), {len(errors)} error(s)")
            return 1
        print(f"{count} spec(s), artifacts in sync")
        return 0
    count, errors = build_mod(args.mod_dir, args.vanilla_root)
    for e in errors:
        print(f"error: {e}")
    if errors:
        print(f"{count} spec(s), {len(errors)} error(s)")
        return 1
    print(f"{count} spec(s) built")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
