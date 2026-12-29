#!/usr/bin/env python3
"""Process-level tests for build_scenario_catalog.py.

Runs the CLI against throwaway fixture mod trees and asserts exit codes plus
error text. No test framework needed: plain asserts, non-zero exit on failure.

Usage:
  python test_build_scenario_catalog.py
"""
from __future__ import annotations

import functools
import re
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

TOOL = Path(__file__).resolve().parent / "build_scenario_catalog.py"

GRAPH = """\
# GER_root

```mermaid
flowchart TD
    n1["GER_remilitarize_the_rhineland"]
    n2["GER_anschluss"]
    n3["GER_demand_sudetenland"]
    n1 --> n2
    n2 --> n3
```
"""

INCLUDE = """\
  focus[id = GER_remilitarize_the_rhineland]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_anschluss]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_demand_sudetenland]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
"""

FORK_GRAPH = """\
# GER_root

```mermaid
flowchart TD
    n1["GER_fork_a"]
    n2["GER_fork_b"]
    n3["GER_fork_c"]
    n1 --> n3
    n2 --> n3
    n1 x--x n2
```
"""

FORK_SPEC = """\
id = "fork_probe"
number = 9
status = "draft"
aggressor = "GER"

targets = { a = ["CZE"], b = ["FRA"] }

notes = "Fork probe."

[ladder]
crises_at_month = 12
peak_at_month = 24

[joiners]
select = "top_n_by_scorer"
n = 2
invite_event = "sandbox_probe.4"

[[paths]]
focuses = ["GER_fork_a", "GER_fork_c"]
"""

FORK_INCLUDE = """\
  focus[id = GER_fork_a]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_fork_b]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_fork_c]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
"""

GOOD_SPEC = """\
id = "axis_expansion"
number = 1
status = "ready"
aggressor = "GER"
key = "axis"

targets = { a = ["CZE", "POL"], b = ["FRA", "ENG"] }

notes = "Rationale."

[ladder]
crises_at_month = 12
peak_at_month = 24
crises_func = "sandbox_fire_axis_crises"
peak_func = "sandbox_fire_axis_peak"

[joiners]
select = "top_n_by_scorer"
n = 2
invite_event = "sandbox_probe.4"

[[paths]]
focuses = ["GER_remilitarize_the_rhineland", "GER_anschluss", "GER_demand_sudetenland"]
"""


SUPPRESS_GRAPH = """\
# GER_root

```mermaid
flowchart TD
    n1["GER_remilitarize_the_rhineland"]
    n2["GER_anschluss"]
    n3["GER_demand_sudetenland"]
    n4["GER_austria_first"]
    n1 --> n2
    n2 --> n3
    n1 --> n4
```
"""

SUPPRESS_INCLUDE = """\
  focus[id = GER_remilitarize_the_rhineland]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_anschluss]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_demand_sudetenland]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_austria_first]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
"""

SUPPRESS_SPEC = """\
id = "axis_expansion"
number = 1
status = "ready"
aggressor = "GER"
key = "axis"

targets = { a = ["CZE", "POL"], b = ["FRA", "ENG"] }

notes = "Rationale."

suppress = ["GER_austria_first"]

[ladder]
crises_at_month = 12
peak_at_month = 24
crises_func = "sandbox_fire_axis_crises"
peak_func = "sandbox_fire_axis_peak"

[joiners]
select = "top_n_by_scorer"
n = 2
invite_event = "sandbox_probe.4"

[[paths]]
focuses = ["GER_remilitarize_the_rhineland", "GER_anschluss", "GER_demand_sudetenland"]
"""


def default_hsl(*scenarios: int) -> str:
    lines = ["sandbox_set_targets():"]
    for n in scenarios or (1,):
        lines.append(f"  if global.sandbox_scenario == {n}:")
        lines.append("    if global.sandbox_target_variant == a:")
        lines.append("      global.&sandbox_targets[].add(CZE)")
    lines += ["", "sandbox_scenario_s7_telemetry():", "  pass", ""]
    return "\n".join(lines)


def tree_from_graph(graph: str) -> str:
    """Compiled-tree stand-in for a graph fixture: one prerequisite block per
    edge, except that mutually exclusive parents share one (they can only be
    alternatives). Tests of other OR blocks pass their own tree."""
    ids = dict(re.findall(r'(n\d+)[\(\[\{]+"([^"]+)"', graph))
    pre: dict[str, list[str]] = {f: [] for f in ids.values()}
    mutex: dict[str, list[str]] = {f: [] for f in ids.values()}
    for a, kind, b in re.findall(r"^\s*(n\d+)\s*(-->|x--x)\s*(n\d+)", graph, re.M):
        (pre if kind == "-->" else mutex)[ids[b]].append(ids[a])
    out = ["focus_tree = {"]
    for focus in ids.values():
        out.append(f"\tfocus = {{\n\t\tid = {focus}")
        parents = pre[focus]
        forked = any(m in parents for p in parents for m in mutex[p])
        for block in ([parents] if forked else [[p] for p in parents]):
            out.append(f"\t\tprerequisite = {{ {' '.join(f'focus = {p}' for p in block)} }}")
        out += [f"\t\tmutually_exclusive = {{ focus = {m} }}" for m in mutex[focus]]
        out.append("\t}")
    return "\n".join(out + ["}"]) + "\n"


def graph_from_tree(tree: str) -> str:
    """Graph fixture for a compiled-tree fixture, as the exporter would write it."""
    path = Path(tempfile.mkdtemp(prefix="spec-tree-")) / "tree.txt"
    path.write_text(tree, encoding="utf-8")
    parsed = _builder().load_tree(path)
    node = {focus: f"n{i}" for i, focus in enumerate(parsed, 1)}
    out = ["```mermaid", "flowchart TD"]
    out += [f'    {n}["{focus}"]' for focus, n in node.items()]
    out += [f"    {node[p]} --> {node[focus]}"
            for focus, (groups, _, _) in parsed.items() for g in groups for p in g if p in node]
    pairs = {tuple(sorted((focus, m))) for focus, (_, mutex, _) in parsed.items() for m in mutex if m in node}
    out += [f"    {node[a]} x--x {node[b]}" for a, b in sorted(pairs)]
    return "\n".join(out + ["```"]) + "\n"


def make_mod(spec_files: dict[str, str], graph: str = GRAPH, include: str = INCLUDE,
             hsl: str | None = None, tree: str | None = None) -> Path:
    if tree is not None and graph == GRAPH:
        graph = graph_from_tree(tree)
        if include == INCLUDE:
            include = "".join(
                f"  focus[id = {focus}]:\n    ai_will_do:\n      +modifier:\n        $ai_sandbox_modifier()\n"
                for focus in re.findall(r'n\d+\["([^"]+)"\]', graph))
    tmp = Path(tempfile.mkdtemp(prefix="spec-test-"))
    (tmp / "docs" / "scenarios").mkdir(parents=True)
    (tmp / "docs" / "gdd" / "National Focuses").mkdir(parents=True)
    (tmp / "common" / "national_focus").mkdir(parents=True)
    (tmp / "common" / "scripted_effects").mkdir(parents=True)
    for name, body in spec_files.items():
        (tmp / "docs" / "scenarios" / name).write_text(textwrap.dedent(body), encoding="utf-8")
    (tmp / "docs" / "gdd" / "National Focuses" / "germany.md").write_text(graph, encoding="utf-8")
    (tmp / "common" / "national_focus" / "germany.include").write_text(include, encoding="utf-8")
    (tmp / "common" / "national_focus" / "germany.txt").write_text(
        tree_from_graph(graph) if tree is None else tree, encoding="utf-8")
    (tmp / "common" / "scripted_effects" / "99_sandbox_scenarios.hsl").write_text(
        default_hsl() if hsl is None else hsl, encoding="utf-8")
    return tmp


def run(mod: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TOOL), str(mod), *extra],
        capture_output=True, text=True,
    )


def test_valid_spec_passes() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "1 spec(s) built" in r.stdout
    catalog = mod / "docs" / "gdd" / "Scenarios Catalog.md"
    assert catalog.is_file()
    text = catalog.read_text(encoding="utf-8")
    assert "Axis expansion" in text
    assert "Rationale." in text
    assert '[["GER_demand_sudetenland"]]' in text


def test_build_deterministic() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    first = (mod / "docs" / "gdd" / "Scenarios Catalog.md").read_bytes()
    assert run(mod).returncode == 0
    second = (mod / "docs" / "gdd" / "Scenarios Catalog.md").read_bytes()
    assert first == second


def test_check_catches_spec_edit() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    assert run(mod, "--check").returncode == 0
    spec = mod / "docs" / "scenarios" / "axis_expansion.toml"
    spec.write_text(spec.read_text(encoding="utf-8").replace("Rationale.", "Changed."), encoding="utf-8")
    r = run(mod, "--check")
    assert r.returncode == 1, r.stdout
    assert "stale" in r.stdout.lower()


def test_splice_converges_and_idempotent() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    inc = mod / "common" / "national_focus" / "germany.include"
    text = inc.read_text(encoding="utf-8")
    assert text.count("$ai_scenario_focus_boost()") == 3
    before = inc.read_bytes()
    assert run(mod).returncode == 0
    assert inc.read_bytes() == before
    assert run(mod, "--check").returncode == 0


def test_unexpected_boost_detected() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    inc = mod / "common" / "national_focus" / "germany.include"
    text = inc.read_text(encoding="utf-8")
    text += '  focus[id = GER_stray_focus]:\n    ai_will_do:\n      +modifier:\n        $ai_sandbox_modifier()\n      +modifier:\n        $ai_scenario_focus_boost()\n'
    inc.write_text(text, encoding="utf-8")
    r = run(mod, "--check")
    assert r.returncode == 1, r.stdout
    assert "GER_stray_focus" in r.stdout


def test_labels_emitted_in_catalog() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    text = (mod / "docs" / "gdd" / "Scenarios Catalog.md").read_text(encoding="utf-8")
    assert "ger_on_cze" in text
    assert "cze_on_ger" in text
    assert "Telemetry labels" in text


def test_shared_pair_no_false_positive() -> None:
    # The same pair-direction logged by another arc's hand branch (arc 2 has
    # no spec) must not read as duplication with the generated axis line.
    hsl = default_hsl() + (
        "  if global.sandbox_scenario == 2 and global.sandbox_scenario_phase < 3:\n"
        "    $sandbox_log_sc(sc_goal, eng_on_ger)\n"
    )
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC}, hsl=hsl)
    assert run(mod).returncode == 0
    r = run(mod, "--check")
    assert r.returncode == 0, r.stdout + r.stderr


def test_duplicate_label_detected() -> None:
    # A label living in both the hand catalog (under a spec'd arc) and the
    # generated file means the old hand-written branch was not deleted.
    hsl = default_hsl() + (
        "  if global.sandbox_scenario == 1 and global.sandbox_scenario_phase < 3:\n"
        "    $sandbox_log_sc(sc_goal, ger_on_cze)\n"
    )
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC}, hsl=hsl)
    assert run(mod).returncode == 0
    r = run(mod, "--check")
    assert r.returncode == 1, r.stdout
    assert "both hand catalog and generated file" in r.stdout


def test_case_drift_detected() -> None:
    hsl = default_hsl() + '  if has_wargoal_against(X):\n    $sandbox_log_sc(sc_goal, GER_on_CZE)\n'
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC}, hsl=hsl)
    assert run(mod).returncode == 0
    r = run(mod, "--check")
    assert r.returncode == 1, r.stdout
    assert "GER_on_CZE" in r.stdout
    assert "differs in case" in r.stdout


def test_gen_rogue_label_detected() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    gen = mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl"
    with gen.open("a", encoding="utf-8") as f:
        f.write("  if has_wargoal_against(X):\n    $sandbox_log_sc(sc_goal, ger_on_zzz)\n")
    r = run(mod, "--check")
    assert r.returncode == 1, r.stdout
    assert "ger_on_zzz" in r.stdout
    assert "not expected from any spec" in r.stdout


def test_reverse_justify_skipped() -> None:
    # A reverse-direction justify label belongs to another arc (where that
    # country is the aggressor); with no spec for it, the check skips it.
    hsl = default_hsl() + "    $sandbox_log_sc(sc_justify, cze_on_ger)\n"
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC}, hsl=hsl)
    assert run(mod).returncode == 0
    r = run(mod, "--check")
    assert r.returncode == 0, r.stdout + r.stderr


GEN_GOLDEN = """\
# Generated from docs/scenarios/*.toml by core/tools/build_scenario_catalog.py -
# do not edit by hand. Hand-written code lives in 99_sandbox_scenarios.hsl.

gen_axis_expansion_set_targets():
  if global.sandbox_target_variant == 0:
    global.&sandbox_targets[].add(CZE)
    global.&sandbox_targets[].add(POL)
  else:
    global.&sandbox_targets[].add(FRA)
    global.&sandbox_targets[].add(ENG)

gen_axis_expansion_seed():
  global.&sandbox_scenario_civil_war_max_months = 12
  GER:
    sandbox_seed_from_targets()

gen_axis_expansion_tick():
  if global.sandbox_scenario == 1 and global.sandbox_scenario_phase == 0 and global.sandbox_scenario_arc_months >= 12:
    global.&sandbox_scenario_phase = 1
    $sandbox_log_sc(sc_phase, crises)
    sandbox_fire_axis_crises()
  elif global.sandbox_scenario == 1 and global.sandbox_scenario_phase == 1 and global.sandbox_scenario_arc_months >= 24:
    if global.sandbox_target_variant == 0:
      GER:
        if has_completed_focus(GER_demand_sudetenland):
          global.&sandbox_scenario_phase = 2
          $sandbox_log_sc(sc_phase, peak)
          sandbox_fire_axis_peak()
        elif global.sandbox_scenario_arc_months >= 36:
          global.&sandbox_scenario_phase = 2
          $sandbox_log_sc(sc_phase, peak)
          sandbox_fire_axis_peak()
    else:
      GER:
        if has_completed_focus(GER_demand_sudetenland):
          global.&sandbox_scenario_phase = 2
          $sandbox_log_sc(sc_phase, peak)
          sandbox_fire_axis_peak()
        elif global.sandbox_scenario_arc_months >= 36:
          global.&sandbox_scenario_phase = 2
          $sandbox_log_sc(sc_phase, peak)
          sandbox_fire_axis_peak()

gen_axis_expansion_roll_variant():
  if global.sandbox_scenario == 1:
    $sandbox_randi(variant_roll, 0, 1, global.sandbox_seed_variant)
    sc_variant_draw = sandbox_draw
    $sandbox_log_sc_rolls()
    if variant_roll == 0:
      global.&sandbox_target_variant = 0
    else:
      global.&sandbox_target_variant = 1

gen_axis_expansion_log_variant():
  if global.sandbox_scenario == 1 and global.sandbox_target_variant == 0:
    $sandbox_log_sc(sc_variant, a)
  elif global.sandbox_scenario == 1 and global.sandbox_target_variant == 1:
    $sandbox_log_sc(sc_variant, b)

gen_axis_expansion_telemetry():
  if global.sandbox_target_variant == 0:
    GER:
      sc_div = num_divisions
      sc_fab = num_of_factories
      $sandbox_log_sc_power()
    if country_exists(CZE):
      CZE:
        sc_div = num_divisions
        sc_fab = num_of_factories
        $sandbox_log_sc_power()
        if has_wargoal_against(GER) or is_justifying_wargoal_against(GER):
          $sandbox_log_sc(sc_goal, cze_on_ger)
    if country_exists(POL):
      POL:
        sc_div = num_divisions
        sc_fab = num_of_factories
        $sandbox_log_sc_power()
        if has_wargoal_against(GER) or is_justifying_wargoal_against(GER):
          $sandbox_log_sc(sc_goal, pol_on_ger)
    GER:
      if has_wargoal_against(CZE) or is_justifying_wargoal_against(CZE):
        $sandbox_log_sc(sc_goal, ger_on_cze)
      if is_justifying_wargoal_against(CZE):
        $sandbox_log_sc(sc_justify, ger_on_cze)
      if has_wargoal_against(POL) or is_justifying_wargoal_against(POL):
        $sandbox_log_sc(sc_goal, ger_on_pol)
      if is_justifying_wargoal_against(POL):
        $sandbox_log_sc(sc_justify, ger_on_pol)
  else:
    GER:
      sc_div = num_divisions
      sc_fab = num_of_factories
      $sandbox_log_sc_power()
    if country_exists(FRA):
      FRA:
        sc_div = num_divisions
        sc_fab = num_of_factories
        $sandbox_log_sc_power()
        if has_wargoal_against(GER) or is_justifying_wargoal_against(GER):
          $sandbox_log_sc(sc_goal, fra_on_ger)
    if country_exists(ENG):
      ENG:
        sc_div = num_divisions
        sc_fab = num_of_factories
        $sandbox_log_sc_power()
        if has_wargoal_against(GER) or is_justifying_wargoal_against(GER):
          $sandbox_log_sc(sc_goal, eng_on_ger)
    GER:
      if has_wargoal_against(FRA) or is_justifying_wargoal_against(FRA):
        $sandbox_log_sc(sc_goal, ger_on_fra)
      if is_justifying_wargoal_against(FRA):
        $sandbox_log_sc(sc_justify, ger_on_fra)
      if has_wargoal_against(ENG) or is_justifying_wargoal_against(ENG):
        $sandbox_log_sc(sc_goal, ger_on_eng)
      if is_justifying_wargoal_against(ENG):
        $sandbox_log_sc(sc_justify, ger_on_eng)

gen_axis_expansion_derail():
  if not country_exists(GER):
    global.&sandbox_scenario_phase = 3
    $sandbox_log_sc(sc_derail, ger_gone)
    $sandbox_log_sc(sc_end, ger_gone)
  elif GER->has_capitulated() or global.sandbox_scenario_capitulated == 1:
    global.&sandbox_scenario_phase = 3
    $sandbox_log_sc(sc_derail, ger_capitulated)
    $sandbox_log_sc(sc_end, ger_capitulated)
  elif GER->is_subject():
    global.&sandbox_scenario_phase = 3
    $sandbox_log_sc(sc_derail, ger_subject)
    $sandbox_log_sc(sc_end, ger_subject)
  else:
    if global.sandbox_target_variant == 0:
      $sandbox_check_targets_derail2(GER, CZE, POL)
    else:
      $sandbox_check_targets_derail2(GER, FRA, ENG)

gen_axis_expansion_pin():
  if sandbox_scenario_pin_is_axis():
    global.&sandbox_scenario_pin = 1
    global.&sandbox_scenario = 1

gen_axis_expansion_eligible():
  if country_exists(GER) and GER->is_ai(yes) and not GER->has_war_with(CZE) and not GER->has_war_with(POL) and not GER->has_war_with(FRA) and not GER->has_war_with(ENG):
    if GER->has_capitulated():
      $sandbox_log_sc(sc_skip_capitulated, axis)
    elif GER->is_subject():
      $sandbox_log_sc(sc_skip_subject, axis)
    elif GER->sandbox_in_civil_war():
      $sandbox_log_sc(sc_skip_civil_war, axis)
    else:
      sandbox_variant_dead = 0
      sandbox_dead_targets = 0
      $sandbox_count_dead_target(GER, CZE)
      $sandbox_count_dead_target(GER, POL)
      if sandbox_dead_targets == 2:
        sandbox_variant_dead = 1
      sandbox_dead_targets = 0
      $sandbox_count_dead_target(GER, FRA)
      $sandbox_count_dead_target(GER, ENG)
      if sandbox_dead_targets == 2:
        sandbox_variant_dead = 1
      if sandbox_variant_dead == 1:
        $sandbox_log_sc(sc_skip_targets, axis)
      else:
        eligible[].add(1)

gen_axis_expansion_pick_log():
  if global.sandbox_scenario == 1:
    $sandbox_log_sc(sc_pick, axis)


sandbox_select_axis_joiners():
  global.&scenario_join_same_ideology = 0
  global.&scenario_join_same_continent = 0
  sandbox_snapshot_join_industry()
  get_sorted_scored_countries(scenario_join_scorer, scenario_join_candidates[], scenario_join_scores[])
  if scenario_join_scores[0] > 0:
    var:scenario_join_candidates[0]:
      country_event:
        id(sandbox_probe.4)
      $sandbox_log_sc(sc_offer, invited)
  if scenario_join_scores[1] > 0:
    var:scenario_join_candidates[1]:
      country_event:
        id(sandbox_probe.4)
      $sandbox_log_sc(sc_offer, invited)
  global.&scenario_join_same_ideology = 0
  global.&scenario_join_same_continent = 0
"""


def test_gen_hsl_golden() -> None:
    import sys
    import textwrap
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_scenario_catalog as b
    import tomllib
    body = GOOD_SPEC
    if body.startswith("\\"):
        body = body[2:] if body[1:2] == "\n" else body[1:]
    data = tomllib.loads(textwrap.dedent(body))
    assert b.render_gen_hsl([("axis_expansion", data)]) == GEN_GOLDEN


def test_fork_prefers_path_side() -> None:
    mod = make_mod({"fork_probe.toml": FORK_SPEC}, graph=FORK_GRAPH, include=FORK_INCLUDE,
                   hsl=default_hsl(9))
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    inc = (mod / "common" / "national_focus" / "germany.include").read_text(encoding="utf-8")
    assert "$ai_scenario_focus_boost()" in inc.split("GER_fork_a")[1].split("focus[id")[0]
    assert "$ai_scenario_focus_boost()" in inc.split("GER_fork_c")[1].split("focus[id")[0]
    assert "$ai_scenario_focus_boost()" not in inc.split("GER_fork_b")[1].split("focus[id")[0]


def test_file_times_and_spec_edit_give_no_stale_graph() -> None:
    import os
    import time
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    spec = mod / "docs" / "scenarios" / "axis_expansion.toml"
    graph = mod / "docs" / "gdd" / "National Focuses" / "germany.md"
    tree = mod / "common" / "national_focus" / "germany.txt"
    old, new = time.time() - 1000, time.time() + 1000
    for touched in (spec, graph, tree):
        for other in (spec, graph, tree):
            os.utime(other, (old, old))
        os.utime(touched, (new, new))
        r = run(mod, "--check")
        assert r.returncode == 0, r.stdout
    os.utime(graph, (old, old))
    spec.write_text(spec.read_text(encoding="utf-8").replace("Rationale.", "Changed."), encoding="utf-8")
    r = run(mod)
    assert r.returncode == 0 and "stale focus graph" not in r.stdout, r.stdout


def two_aggressor_mod() -> Path:
    """GER and ITA arcs, each with its own graph, tree and include."""
    ita = (GOOD_SPEC.replace('id = "axis_expansion"', 'id = "roman_expansion"')
           .replace("number = 1", "number = 2").replace('aggressor = "GER"', 'aggressor = "ITA"')
           .replace('key = "axis"', 'key = "rome"').replace("sandbox_fire_axis", "sandbox_fire_rome")
           .replace("GER_", "ITA_"))
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC, "roman_expansion.toml": ita}, hsl=default_hsl(1, 2))
    graph = GRAPH.replace("GER_", "ITA_")
    (mod / "docs" / "gdd" / "National Focuses" / "italy.md").write_text(graph, encoding="utf-8")
    (mod / "common" / "national_focus" / "italy.txt").write_text(tree_from_graph(graph), encoding="utf-8")
    (mod / "common" / "national_focus" / "italy.include").write_text(
        INCLUDE.replace("GER_", "ITA_"), encoding="utf-8")
    return mod


def test_graph_differing_from_tree_fails_for_its_aggressor_only() -> None:
    cases = {
        "missing focus GER_side": ('    n4["GER_side"]\n', ""),
        "extra focus GER_ghost": ("    n1 --> n2\n", '    n9["GER_ghost"]\n    n1 --> n2\n'),
        "missing prerequisite GER_remilitarize_the_rhineland -> GER_anschluss": ("    n1 --> n2\n", ""),
        "extra prerequisite GER_side -> GER_anschluss": ("    n1 --> n2\n", "    n1 --> n2\n    n4 --> n2\n"),
        "missing mutual exclusion GER_demand_sudetenland x GER_side": ("    n3 x--x n4\n", ""),
        "extra mutual exclusion GER_anschluss x GER_side": ("    n3 x--x n4\n", "    n3 x--x n4\n    n2 x--x n4\n"),
    }
    mod = two_aggressor_mod()
    graph = mod / "docs" / "gdd" / "National Focuses" / "germany.md"
    side = GRAPH.replace("    n1 --> n2\n", '    n4["GER_side"]\n    n1 --> n2\n    n3 x--x n4\n')
    graph.write_text(side, encoding="utf-8")
    (mod / "common" / "national_focus" / "germany.txt").write_text(tree_from_graph(side), encoding="utf-8")
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    good = graph.read_text(encoding="utf-8")
    for message, (old, new) in cases.items():
        assert old in good, message
        graph.write_text(good.replace(old, new), encoding="utf-8")
        for r in (run(mod, "--check"), run(mod)):
            assert r.returncode == 1, (message, r.stdout)
            assert "stale focus graph for GER: export focus graphs first (germany.md" in r.stdout, r.stdout
            assert message in r.stdout, (message, r.stdout)
            assert "for ITA" not in r.stdout, r.stdout


def test_tree_keywords_ignore_case() -> None:
    lower = "prerequisite = { focus = GER_left focus = GER_right }"
    tree = OR_TREE.replace(lower, "Prerequisite = { focus = GER_left Focus = GER_right }")
    assert tree != OR_TREE
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC}, tree=tree)
    parsed = _builder().load_tree(mod / "common" / "national_focus" / "germany.txt")
    assert parsed["GER_anschluss"][0] == [["GER_left", "GER_right"]], parsed["GER_anschluss"]
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr


def test_spec_number_missing_from_code_fails() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC}, hsl=default_hsl(2))
    r = run(mod, "--check")
    assert r.returncode == 1, r.stdout
    assert "matches no arc" in r.stdout


def test_offered_id_without_numbered_spec_fails() -> None:
    offers = ("sandbox_scenario_maybe_repick():\n"
              "  eligible[].add(1)\n"
              "  # eligible[].add(5) in a comment is no offer\n"
              "  eligible[].add(7)\n")
    draft = (GOOD_SPEC.replace('id = "axis_expansion"', 'id = "parked"')
             .replace('status = "ready"', 'status = "draft"').replace("number = 1\n", ""))
    specs = {"axis_expansion.toml": GOOD_SPEC, "parked.toml": draft}
    mod = make_mod(specs, hsl=default_hsl(1) + offers.replace("  eligible[].add(7)\n", ""))
    assert run(mod).returncode == 0
    assert run(mod, "--check").returncode == 0
    (mod / "common" / "scripted_effects" / "99_sandbox_scenarios.hsl").write_text(
        default_hsl(1) + offers, encoding="utf-8")
    for r in (run(mod, "--check"), run(mod)):
        assert r.returncode == 1, r.stdout
        assert "offers arc 7, which no spec with a number declares" in r.stdout, r.stdout
        assert "offers arc 1" not in r.stdout and "offers arc 5" not in r.stdout, r.stdout


def test_stale_boost_pruned_on_apply() -> None:
    # Issue 30: an out-of-plan focus is stripped of both owned splices on
    # apply, and --check fails until it is.
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC}, hsl=default_hsl())
    inc = mod / "common" / "national_focus" / "germany.include"
    text = inc.read_text(encoding="utf-8")
    text += (
        '  focus[id = GER_stray_focus]:\n'
        '    ai_will_do:\n'
        '      +modifier:\n'
        '        $ai_sandbox_modifier()\n'
        '      +modifier:\n'
        '        $ai_scenario_focus_boost()\n'
        '    +completion_reward:\n'
        '      $sandbox_log_sc_focus(GER_stray_focus)\n'
    )
    inc.write_text(text, encoding="utf-8")
    r = run(mod, "--check")
    assert r.returncode == 1, r.stdout
    assert "GER_stray_focus" in r.stdout
    assert run(mod).returncode == 0
    after = inc.read_text(encoding="utf-8")
    stray = after.split("GER_stray_focus")[1].split("focus[id")[0]
    assert "$ai_scenario_focus_boost" not in stray
    assert "$sandbox_log_sc_focus(GER_stray_focus)" not in after
    assert run(mod, "--check").returncode == 0


def focus_block(inc: str, fid: str) -> str:
    for chunk in inc.split("focus[id = ")[1:]:
        if chunk.startswith(fid):
            return chunk
    raise AssertionError(f"focus {fid!r} not found")


def test_focus_log_added_on_apply() -> None:
    # Issue 31: every boosted focus carries one sc_focus block for its id.
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    inc = (mod / "common" / "national_focus" / "germany.include").read_text(encoding="utf-8")
    for fid in ("GER_remilitarize_the_rhineland", "GER_anschluss", "GER_demand_sudetenland"):
        block = focus_block(inc, fid)
        assert "+completion_reward:" in block, fid
        assert f"$sandbox_log_sc_focus({fid})" in block, fid


def test_missing_focus_log_detected() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    inc = mod / "common" / "national_focus" / "germany.include"
    text = inc.read_text(encoding="utf-8")
    text = text.replace(
        "    +completion_reward:\n      $sandbox_log_sc_focus(GER_anschluss)\n", "", 1)
    inc.write_text(text, encoding="utf-8")
    r = run(mod, "--check")
    assert r.returncode == 1, r.stdout
    assert "sc_focus" in r.stdout
    assert run(mod).returncode == 0
    assert "$sandbox_log_sc_focus(GER_anschluss)" in inc.read_text(encoding="utf-8")


def test_focus_log_idempotent() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    inc = mod / "common" / "national_focus" / "germany.include"
    before = inc.read_bytes()
    assert run(mod).returncode == 0
    assert inc.read_bytes() == before
    assert run(mod, "--check").returncode == 0


def test_suppress_added_and_pruned() -> None:
    mod = make_mod({"axis_expansion.toml": SUPPRESS_SPEC}, graph=SUPPRESS_GRAPH, include=SUPPRESS_INCLUDE)
    assert run(mod).returncode == 0
    inc = mod / "common" / "national_focus" / "germany.include"
    assert "$ai_scenario_focus_suppress()" in focus_block(inc.read_text(encoding="utf-8"), "GER_austria_first")
    assert run(mod, "--check").returncode == 0
    spec = mod / "docs" / "scenarios" / "axis_expansion.toml"
    spec.write_text(SUPPRESS_SPEC.replace('suppress = ["GER_austria_first"]\n\n', ""), encoding="utf-8")
    assert run(mod).returncode == 0
    assert "$ai_scenario_focus_suppress()" not in inc.read_text(encoding="utf-8")
    assert run(mod, "--check").returncode == 0


def test_suppress_missing_detected() -> None:
    mod = make_mod({"axis_expansion.toml": SUPPRESS_SPEC}, graph=SUPPRESS_GRAPH, include=SUPPRESS_INCLUDE)
    assert run(mod).returncode == 0
    inc = mod / "common" / "national_focus" / "germany.include"
    text = inc.read_text(encoding="utf-8").replace(
        "      +modifier:\n        $ai_scenario_focus_suppress()\n", "", 1)
    inc.write_text(text, encoding="utf-8")
    r = run(mod, "--check")
    assert r.returncode == 1, r.stdout
    assert "suppress" in r.stdout
    assert run(mod).returncode == 0
    assert "$ai_scenario_focus_suppress()" in inc.read_text(encoding="utf-8")


def test_suppress_in_path_fails() -> None:
    bad = SUPPRESS_SPEC.replace('["GER_austria_first"]', '["GER_anschluss"]')
    mod = make_mod({"axis_expansion.toml": bad}, graph=SUPPRESS_GRAPH, include=SUPPRESS_INCLUDE)
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "also in a path" in r.stdout


def test_suppress_unknown_focus_fails() -> None:
    bad = SUPPRESS_SPEC.replace('["GER_austria_first"]', '["GER_nowhere"]')
    mod = make_mod({"axis_expansion.toml": bad}, graph=SUPPRESS_GRAPH, include=SUPPRESS_INCLUDE)
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "GER_nowhere" in r.stdout


def test_joiners_require_sets_flags() -> None:
    spec = GOOD_SPEC.replace(
        'invite_event = "sandbox_probe.4"',
        'invite_event = "sandbox_probe.4"\nrequire = ["same_ideology", "same_continent"]')
    mod = make_mod({"axis_expansion.toml": spec})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "sandbox_select_axis_joiners():" in gen
    assert "global.&scenario_join_same_ideology = 1" in gen
    assert "global.&scenario_join_same_continent = 1" in gen
    assert "id(sandbox_probe.4)" in gen


def test_joiners_missing_invite_event_fails() -> None:
    spec = GOOD_SPEC.replace('invite_event = "sandbox_probe.4"\n', "")
    mod = make_mod({"axis_expansion.toml": spec})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "invite_event" in r.stdout


def test_joiners_bad_require_fails() -> None:
    spec = GOOD_SPEC.replace(
        'invite_event = "sandbox_probe.4"',
        'invite_event = "sandbox_probe.4"\nrequire = ["nonsense"]')
    mod = make_mod({"axis_expansion.toml": spec})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "require" in r.stdout


def test_single_variant_spec_builds() -> None:
    spec = GOOD_SPEC.replace(
        'targets = { a = ["CZE", "POL"], b = ["FRA", "ENG"] }',
        'targets = { a = ["CZE", "POL"] }')
    mod = make_mod({"axis_expansion.toml": spec})
    assert run(mod).returncode == 0
    assert run(mod, "--check").returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "if global.sandbox_target_variant == 0:" in gen  # no dangling else on one variant


def test_spec_file_may_be_tag_prefixed() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    spec = mod / "docs" / "scenarios" / "axis_expansion.toml"
    spec.rename(mod / "docs" / "scenarios" / "GER_axis_expansion.toml")
    assert run(mod).returncode == 0
    assert run(mod, "--check").returncode == 0


def test_spec_file_wrong_tag_prefix_fails() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    spec = mod / "docs" / "scenarios" / "axis_expansion.toml"
    spec.rename(mod / "docs" / "scenarios" / "ITA_axis_expansion.toml")
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "does not match the file name" in r.stdout


def test_suppress_overrides_boost_closure() -> None:
    # Suppressing an OR alternative that sits in the boost closure is legal:
    # suppress wins, the focus is not boosted (only suppressed), and the path
    # still reaches its goal through the other branch.
    spec = FORK_SPEC.replace('notes = "Fork probe."',
                             'notes = "Fork probe."\nsuppress = ["GER_fork_b"]')
    mod = make_mod({"fork_probe.toml": spec}, graph=FORK_GRAPH, include=FORK_INCLUDE,
                   hsl=default_hsl(9))
    assert run(mod).returncode == 0
    inc = (mod / "common" / "national_focus" / "germany.include").read_text(encoding="utf-8")
    b = focus_block(inc, "GER_fork_b")
    assert "$ai_scenario_focus_suppress()" in b
    assert "$ai_scenario_focus_boost" not in b
    assert "$ai_scenario_focus_boost()" in focus_block(inc, "GER_fork_a")
    assert run(mod, "--check").returncode == 0


def test_hold_gate_generates_hold_block() -> None:
    spec = GOOD_SPEC.replace(
        'notes = "Rationale."',
        'notes = "Rationale."\n\n[gate]\nhold_ideology = "neutrality"\nhold_focus = "GER_anschluss"\nhold_max_months = 30\nhold_reason = "no_regime_change"')
    mod = make_mod({"axis_expansion.toml": spec})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "GER->has_government(neutrality)" in gen
    assert "global.&sandbox_scenario_hold_months += 1" in gen
    assert "$sandbox_log_sc(sc_derail, no_regime_change)" in gen
    assert run(mod, "--check").returncode == 0


# Variant a goes on to GER_left_end, variant b to GER_right_end. GER_fork closes
# the trunk before the government, GER_abandon closes both ends behind it.
HELD_TREE = """\
focus_tree = {
\tfocus = { id = GER_fork mutually_exclusive = { focus = GER_government } }
\tfocus = { id = GER_government }
\tfocus = { id = GER_abandon mutually_exclusive = { focus = GER_both } }
\tfocus = {
\t\tid = GER_both
\t\tprerequisite = { focus = GER_government }
\t}
\tfocus = { id = GER_no_left mutually_exclusive = { focus = GER_left_end } }
\tfocus = {
\t\tid = GER_left_end
\t\tprerequisite = { focus = GER_both }
\t}
\tfocus = {
\t\tid = GER_right_end
\t\tprerequisite = { focus = GER_both }
\t}
}
"""

HELD_GATE = ('[gate]\nhold_ideology = "neutrality"\nhold_focus = "GER_government"\n'
             'hold_max_months = 30\nhold_reason = "no_regime_change"')

HELD_SPEC = GOOD_SPEC.split("[[paths]]")[0].replace("[ladder]", HELD_GATE + "\n\n[ladder]") + """\
[[paths]]
variants = ["a"]
focuses = ["GER_government", "GER_both", "GER_left_end"]

[[paths]]
variants = ["b"]
focuses = ["GER_government", "GER_both", "GER_right_end"]
"""


def _holds(trigger_text: str, name: str, completed: set[str]) -> bool:
    """Evaluate a generated trigger of has_completed_focus / AND / OR lines."""
    block = trigger_text.split(f"{name}():\n", 1)[1].split("\n\n")[0]
    lines = [(len(line) - len(line.lstrip()), line.strip()) for line in block.splitlines()]

    def node(i: int) -> tuple[bool, int]:
        indent, text = lines[i]
        if text in ("OR:", "AND:"):
            values, i = [], i + 1
            while i < len(lines) and lines[i][0] > indent:
                value, i = node(i)
                values.append(value)
            return (any if text == "OR:" else all)(values), i
        negated = text.startswith("not ")
        focus = text.removeprefix("not ").removeprefix("has_completed_focus(").removesuffix(")")
        assert text.removeprefix("not ").startswith("has_completed_focus("), text
        return (focus in completed) != negated, i + 1

    return node(0)[0]


def _build_held(spec: str = HELD_SPEC) -> tuple[str, str, Path]:
    mod = make_mod({"axis_expansion.toml": spec}, tree=HELD_TREE)
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    triggers = (mod / "common" / "scripted_triggers"
                / "99_sandbox_scenario_path_gen.hsl").read_text(encoding="utf-8")
    return gen, triggers, mod


def test_held_arc_with_closed_path_ends_with_its_own_reason() -> None:
    gen, triggers, mod = _build_held()
    assert ("    if global.sandbox_scenario_had_government == 0 and GER->sandbox_axis_government_closed():\n"
            "      global.&sandbox_scenario_phase = 3\n"
            "      $sandbox_log_sc(sc_derail, path_closed)\n"
            "      $sandbox_log_sc(sc_end, path_closed)\n") in gen, gen
    assert ("    elif global.sandbox_scenario_had_government == 1 and global.sandbox_target_variant == 1"
            " and GER->sandbox_axis_variant_b_closed():\n") in gen, gen
    assert "      global.&sandbox_scenario_had_government = 1\n" in gen
    assert _holds(triggers, "sandbox_axis_government_closed", {"GER_fork"})
    # behind the government: only the arc that has had it looks there
    assert not _holds(triggers, "sandbox_axis_government_closed", {"GER_abandon"})
    assert _holds(triggers, "sandbox_axis_variant_a_closed", {"GER_government", "GER_abandon"})
    assert run(mod, "--check").returncode == 0


def test_held_arc_with_open_path_waits_and_unheld_arc_is_untouched() -> None:
    gen, triggers, _mod = _build_held()
    for name in ("sandbox_axis_government_closed", "sandbox_axis_variant_a_closed"):
        assert not _holds(triggers, name, set())
    assert ("    if global.sandbox_scenario_phase < 3 and global.sandbox_scenario_hold_months >= 30:\n") in gen
    # the closed tests sit inside the branch of the wrong government only
    held = gen.split("gen_axis_expansion_derail():\n")[1]
    assert held.index("has_government(neutrality)") < held.index("path_closed") < held.index("  else:")
    plain = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(plain).returncode == 0
    text = (plain / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "path_closed)" not in text and "had_government" not in text


def test_closed_path_of_the_other_variant_does_not_end_the_arc() -> None:
    _gen, triggers, _mod = _build_held()
    taken = {"GER_government", "GER_no_left"}
    assert _holds(triggers, "sandbox_axis_variant_a_closed", taken)
    assert not _holds(triggers, "sandbox_axis_variant_b_closed", taken)
    assert not _holds(triggers, "sandbox_axis_government_closed", taken)


def test_completed_focus_is_never_closed_and_civil_war_is_not_read() -> None:
    """The civil war of the path, fought before the government is there, ends
    nothing: the tests read completed forks and `hold_lost` only."""
    _gen, triggers, _mod = _build_held()
    assert not _holds(triggers, "sandbox_axis_government_closed", {"GER_government", "GER_fork"})
    body = triggers.split("sandbox_axis_government_closed():\n")[1].split("\n\n")[0]
    assert "civil" not in body and "focus_progress" not in body, body


def test_hold_lost_joins_the_government_test() -> None:
    mod = make_mod({"axis_expansion.toml": HELD_SPEC.replace(
        'hold_max_months = 30', 'hold_lost = "sandbox_axis_lost"\nhold_max_months = 30')}, tree=HELD_TREE)
    r = run(mod)
    assert r.returncode == 1 and "gate.hold_lost trigger 'sandbox_axis_lost' is not defined" in r.stdout, r.stdout
    (mod / "common" / "scripted_triggers").mkdir(parents=True, exist_ok=True)
    (mod / "common" / "scripted_triggers" / "hand.hsl").write_text("sandbox_axis_lost:\n  always(yes)\n",
                                                                   encoding="utf-8")
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    triggers = (mod / "common" / "scripted_triggers"
                / "99_sandbox_scenario_path_gen.hsl").read_text(encoding="utf-8")
    assert "sandbox_axis_government_closed():\n  OR:\n    sandbox_axis_lost()\n" in triggers, triggers


def test_hold_focus_is_required_and_on_every_variant_path() -> None:
    r = run(make_mod({"axis_expansion.toml": HELD_SPEC.replace('hold_focus = "GER_government"\n', "")},
                     tree=HELD_TREE))
    assert r.returncode == 1 and "gate.hold_focus must name" in r.stdout, r.stdout
    r = run(make_mod({"axis_expansion.toml": HELD_SPEC.replace(
        'hold_focus = "GER_government"', 'hold_focus = "GER_left_end"')}, tree=HELD_TREE))
    assert r.returncode == 1 and "not on the path of variant(s) b" in r.stdout, r.stdout
    r = run(make_mod({"axis_expansion.toml": support_spec(SUPPORT_HOLD + '\nhold_focus = "GER_anschluss"')}))
    assert r.returncode == 1 and "goes with gate.hold_ideology only" in r.stdout, r.stdout


def test_hold_gate_partial_fields_fail() -> None:
    spec = GOOD_SPEC.replace(
        'notes = "Rationale."',
        'notes = "Rationale."\n\n[gate]\nhold_ideology = "neutrality"')
    mod = make_mod({"axis_expansion.toml": spec})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "hold fields come as a set" in r.stdout


SUPPORT_HOLD = (
    'hold_support = "communism"\nhold_support_min = 0.3\nhold_support_focus = "GER_anschluss"\n'
    'hold_max_months = 30\nhold_reason = "no_communist_support"')


def support_spec(gate: str = SUPPORT_HOLD) -> str:
    return GOOD_SPEC.replace('notes = "Rationale."', f'notes = "Rationale."\n\n[gate]\n{gate}')


def test_support_hold_generates_latched_block_and_trigger() -> None:
    mod = make_mod({"axis_expansion.toml": support_spec()})
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert ("  if global.sandbox_scenario_phase == 0 and global.sandbox_scenario_hold_passed == 0"
            " and country_exists(GER):\n    if GER->sandbox_axis_hold_passed():\n"
            "      global.&sandbox_scenario_hold_passed = 1\n") in gen, gen
    assert "      global.&sandbox_scenario_arc_months -= 1\n" in gen
    assert "      if global.sandbox_scenario_hold_months >= 30:\n" in gen
    assert "$sandbox_log_sc(sc_derail, no_communist_support)" in gen
    assert "$sandbox_log_sc(sc_end, no_communist_support)" in gen
    triggers = (mod / "common" / "scripted_triggers"
                / "99_sandbox_scenario_path_gen.hsl").read_text(encoding="utf-8")
    assert ("sandbox_axis_hold_passed():\n  OR:\n    has_completed_focus(GER_anschluss)\n"
            "    raw communism > 0.3\n") in triggers, triggers
    assert run(mod, "--check").returncode == 0


def test_ideology_hold_has_no_latch() -> None:
    mod = make_mod({"axis_expansion.toml": support_spec(
        'hold_ideology = "neutrality"\nhold_focus = "GER_anschluss"\nhold_max_months = 30\nhold_reason = "no_regime_change"')})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "hold_passed" not in gen
    assert "global.&sandbox_scenario_arc_months = 0" in gen


def test_both_hold_forms_fail() -> None:
    mod = make_mod({"axis_expansion.toml": support_spec(SUPPORT_HOLD + '\nhold_ideology = "neutrality"')})
    r = run(mod)
    assert r.returncode == 1 and "not both" in r.stdout, r.stdout


def test_support_hold_partial_fields_fail() -> None:
    for line in SUPPORT_HOLD.split("\n"):
        mod = make_mod({"axis_expansion.toml": support_spec(SUPPORT_HOLD.replace(line, ""))})
        r = run(mod)
        assert r.returncode == 1 and "hold fields come as a set" in r.stdout, (line, r.stdout)


def test_support_hold_bad_values_fail() -> None:
    cases = [
        ('"communism"', '"marxism"', "hold_support must be one of"),
        ("= 0.3", "= 1.5", "hold_support_min must be a number from 0 to 1"),
        ("= 0.3", "= -0.1", "hold_support_min must be a number from 0 to 1"),
        ("= 0.3", "= true", "hold_support_min must be a number from 0 to 1"),
        ('"GER_anschluss"', '"GER_nope"', "hold_support_focus 'GER_nope' not in"),
        ("= 30", "= 0", "hold_max_months must be a positive integer"),
    ]
    for old, new, message in cases:
        mod = make_mod({"axis_expansion.toml": support_spec(SUPPORT_HOLD.replace(old, new))})
        r = run(mod)
        assert r.returncode == 1 and message in r.stdout, (new, r.stdout)


def eligible_line(gen: str, func: str = "gen_axis_expansion_eligible():") -> str:
    lines = gen.splitlines()
    return lines[lines.index(func) + 1]


def test_has_dlc_absent_emits_no_dlc_gate() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "has_dlc" not in gen
    assert eligible_line(gen) == (
        "  if country_exists(GER) and GER->is_ai(yes)"
        " and not GER->has_war_with(CZE) and not GER->has_war_with(POL)"
        " and not GER->has_war_with(FRA) and not GER->has_war_with(ENG):"
    )
    assert run(mod, "--check").returncode == 0


def test_has_dlc_empty_list_emits_no_dlc_gate() -> None:
    spec = GOOD_SPEC.replace('key = "axis"', 'key = "axis"\nhas_dlc = []')
    mod = make_mod({"axis_expansion.toml": spec})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "has_dlc" not in gen
    assert run(mod, "--check").returncode == 0


def test_has_dlc_single_entry_gates_eligible() -> None:
    spec = GOOD_SPEC.replace('key = "axis"', 'key = "axis"\nhas_dlc = ["Man the Guns"]')
    mod = make_mod({"axis_expansion.toml": spec})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    line = eligible_line(gen)
    assert 'and has_dlc("Man the Guns")' in line
    assert line.endswith('and has_dlc("Man the Guns"):')
    assert run(mod, "--check").returncode == 0


def test_has_dlc_multiple_entries_gate_eligible() -> None:
    spec = GOOD_SPEC.replace(
        'key = "axis"', 'key = "axis"\nhas_dlc = ["Man the Guns", "La Resistance"]')
    mod = make_mod({"axis_expansion.toml": spec})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    line = eligible_line(gen)
    assert line.count('has_dlc("') == 2
    assert 'and has_dlc("Man the Guns") and has_dlc("La Resistance")' in line
    assert run(mod, "--check").returncode == 0


def test_has_dlc_not_a_list_fails() -> None:
    spec = GOOD_SPEC.replace('key = "axis"', 'key = "axis"\nhas_dlc = "Man the Guns"')
    mod = make_mod({"axis_expansion.toml": spec})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "has_dlc" in r.stdout


def test_has_dlc_empty_string_fails() -> None:
    spec = GOOD_SPEC.replace('key = "axis"', 'key = "axis"\nhas_dlc = [""]')
    mod = make_mod({"axis_expansion.toml": spec})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "has_dlc" in r.stdout


def test_has_dlc_whitespace_string_fails() -> None:
    spec = GOOD_SPEC.replace('key = "axis"', 'key = "axis"\nhas_dlc = ["  "]')
    mod = make_mod({"axis_expansion.toml": spec})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "has_dlc" in r.stdout


def test_has_dlc_non_string_fails() -> None:
    spec = GOOD_SPEC.replace('key = "axis"', 'key = "axis"\nhas_dlc = [1]')
    mod = make_mod({"axis_expansion.toml": spec})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "has_dlc" in r.stdout


def test_has_dlc_any_empty_list_emits_no_dlc_gate() -> None:
    spec = GOOD_SPEC.replace('key = "axis"', 'key = "axis"\nhas_dlc_any = []')
    mod = make_mod({"axis_expansion.toml": spec})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "has_dlc" not in gen
    assert run(mod, "--check").returncode == 0


def test_has_dlc_any_single_entry_gates_eligible() -> None:
    spec = GOOD_SPEC.replace('key = "axis"', 'key = "axis"\nhas_dlc_any = ["No Step Back"]')
    mod = make_mod({"axis_expansion.toml": spec})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    line = eligible_line(gen)
    assert line.endswith('and has_dlc("No Step Back"):')
    assert " or " not in line
    assert run(mod, "--check").returncode == 0


def test_has_dlc_any_multiple_entries_gate_eligible() -> None:
    spec = GOOD_SPEC.replace(
        'key = "axis"',
        'key = "axis"\nhas_dlc_any = ["Poland: United and Ready", "No Step Back"]')
    mod = make_mod({"axis_expansion.toml": spec})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    line = eligible_line(gen)
    assert 'and (has_dlc("Poland: United and Ready") or has_dlc("No Step Back"))' in line
    assert run(mod, "--check").returncode == 0


def test_has_dlc_and_any_both_gate_eligible() -> None:
    spec = GOOD_SPEC.replace(
        'key = "axis"',
        'key = "axis"\nhas_dlc = ["Man the Guns"]\nhas_dlc_any = ["Poland: United and Ready", "No Step Back"]')
    mod = make_mod({"axis_expansion.toml": spec})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    line = eligible_line(gen)
    assert 'and has_dlc("Man the Guns")' in line
    assert 'and (has_dlc("Poland: United and Ready") or has_dlc("No Step Back"))' in line
    assert run(mod, "--check").returncode == 0


def test_has_dlc_any_not_a_list_fails() -> None:
    spec = GOOD_SPEC.replace('key = "axis"', 'key = "axis"\nhas_dlc_any = "No Step Back"')
    mod = make_mod({"axis_expansion.toml": spec})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "has_dlc_any" in r.stdout


def test_has_dlc_any_empty_string_fails() -> None:
    spec = GOOD_SPEC.replace('key = "axis"', 'key = "axis"\nhas_dlc_any = ["  "]')
    mod = make_mod({"axis_expansion.toml": spec})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "has_dlc_any" in r.stdout


def test_has_dlc_any_non_string_fails() -> None:
    spec = GOOD_SPEC.replace('key = "axis"', 'key = "axis"\nhas_dlc_any = [1]')
    mod = make_mod({"axis_expansion.toml": spec})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "has_dlc_any" in r.stdout


def test_poland_graph_alias() -> None:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_scenario_catalog as b
    assert b.graph_path_for(Path("mod"), "POL").name == "poland.md"
    assert b.include_path_for(Path("mod"), "POL").name == "poland.include"


def test_romania_graph_alias() -> None:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_scenario_catalog as b
    assert b.graph_path_for(Path("mod"), "ROM").name == "romania.md"
    assert b.include_path_for(Path("mod"), "ROM").name == "romania.include"


def test_persia_graph_alias() -> None:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_scenario_catalog as b
    assert b.graph_path_for(Path("mod"), "PER").name == "persia.md"
    assert b.include_path_for(Path("mod"), "PER").name == "persia.include"


def test_civil_war_max_months_absent_stamps_default_12() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "global.&sandbox_scenario_civil_war_max_months = 12" in gen
    assert run(mod, "--check").returncode == 0


def test_civil_war_max_months_declared_stamps_value() -> None:
    spec = GOOD_SPEC.replace(
        'notes = "Rationale."',
        'notes = "Rationale."\n\n[gate]\ncivil_war_max_months = 24')
    mod = make_mod({"axis_expansion.toml": spec})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "global.&sandbox_scenario_civil_war_max_months = 24" in gen
    assert run(mod, "--check").returncode == 0


def test_civil_war_max_months_with_hold_stamps_value() -> None:
    spec = GOOD_SPEC.replace(
        'notes = "Rationale."',
        'notes = "Rationale."\n\n[gate]\nhold_ideology = "neutrality"\nhold_focus = "GER_anschluss"'
        '\nhold_max_months = 30\nhold_reason = "no_regime_change"'
        '\ncivil_war_max_months = 18')
    mod = make_mod({"axis_expansion.toml": spec})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "global.&sandbox_scenario_civil_war_max_months = 18" in gen
    assert run(mod, "--check").returncode == 0


def test_civil_war_max_months_below_12_fails() -> None:
    spec = GOOD_SPEC.replace(
        'notes = "Rationale."',
        'notes = "Rationale."\n\n[gate]\ncivil_war_max_months = 6')
    mod = make_mod({"axis_expansion.toml": spec})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "civil_war_max_months" in r.stdout


def test_civil_war_max_months_non_int_fails() -> None:
    spec = GOOD_SPEC.replace(
        'notes = "Rationale."',
        'notes = "Rationale."\n\n[gate]\ncivil_war_max_months = "24"')
    mod = make_mod({"axis_expansion.toml": spec})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "civil_war_max_months" in r.stdout


def test_turkey_graph_alias() -> None:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_scenario_catalog as b
    assert b.graph_path_for(Path("mod"), "TUR").name == "turkey.md"
    assert b.include_path_for(Path("mod"), "TUR").name == "turkey.include"


def test_brazil_graph_alias() -> None:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_scenario_catalog as b
    assert b.graph_path_for(Path("mod"), "BRA").name == "brazil.md"
    assert b.include_path_for(Path("mod"), "BRA").name == "brazil.include"


def test_china_sea_graph_alias() -> None:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_scenario_catalog as b
    assert b.graph_path_for(Path("mod"), "CHI").name == "china_nationalist_sea.md"
    assert b.include_path_for(Path("mod"), "CHI").name == "china_nationalist_sea.include"


KAISER_PROBE_SPEC = """\
id = "kaiser_probe"
number = 16
status = "ready"
aggressor = "GER"
key = "kaiser"

targets = { a = ["BEL", "LUX"], b = ["POL"] }

notes = "Kaiser probe."

suppress = ["GER_remilitarize_the_rhineland"]

[ladder]
crises_at_month = 14
peak_at_month = 28
crises_func = "sandbox_fire_kaiser_crises"
peak_func = "sandbox_fire_kaiser_peak"

[joiners]
select = "top_n_by_scorer"
n = 2
invite_event = "sandbox_probe.4"

[[paths]]
variants = ["a"]
focuses = ["GER_anschluss", "GER_demand_sudetenland"]

[[paths]]
variants = ["b"]
focuses = ["GER_anschluss"]
"""


def test_multi_arc_aggressor_scopes_boosts_and_suppresses() -> None:
    # Two wired arcs share aggressor GER: every boost/suppress splice must
    # carry its own arc number so arc 16's suppress of remilitarize (an
    # arc-1 key focus) never closes it during arc 1, and vice versa.
    mod = make_mod(
        {"axis_expansion.toml": GOOD_SPEC, "kaiser_probe.toml": KAISER_PROBE_SPEC},
        hsl=default_hsl(1, 16))
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    inc = (mod / "common" / "national_focus" / "germany.include").read_text(encoding="utf-8")
    assert "$ai_scenario_focus_boost_arc(1)" in inc
    assert "$ai_scenario_focus_boost_arc(16)" in inc
    assert "$ai_scenario_focus_boost_variant_arc(16, 0)" in inc
    assert "$ai_scenario_focus_suppress_arc(16)" in inc
    assert "$ai_scenario_focus_boost()" not in inc
    assert "$ai_scenario_focus_suppress()" not in inc
    block = focus_block(inc, "GER_remilitarize_the_rhineland")
    assert "$ai_scenario_focus_boost_arc(1)" in block
    assert "$ai_scenario_focus_suppress_arc(16)" in block
    assert run(mod, "--check").returncode == 0


AFTER_GRAPH = """\
# GER_root

```mermaid
flowchart TD
    n1["GER_remilitarize_the_rhineland"]
    n2["GER_anschluss"]
    n3["GER_demand_sudetenland"]
    n4["GER_austria_first"]
    n1 --> n2
    n2 --> n3
    n2 --> n4
```
"""

AFTER_INCLUDE = """\
  focus[id = GER_remilitarize_the_rhineland]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_anschluss]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_demand_sudetenland]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_austria_first]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
"""

AFTER_SPEC = """\
id = "axis_expansion"
number = 1
status = "ready"
aggressor = "GER"
key = "axis"

targets = { a = ["CZE", "POL"], b = ["FRA", "ENG"] }

notes = "Rationale."

[ladder]
crises_at_month = 12
peak_at_month = 24
crises_func = "sandbox_fire_axis_crises"
peak_func = "sandbox_fire_axis_peak"

[joiners]
select = "top_n_by_scorer"
n = 2
invite_event = "sandbox_probe.4"

[[paths]]
focuses = ["GER_anschluss"]

[[paths]]
after = ["GER_anschluss"]
focuses = ["GER_demand_sudetenland", "GER_austria_first"]
"""


def test_after_gate_generates_gated_boost() -> None:
    mod = make_mod({"axis_expansion.toml": AFTER_SPEC}, graph=AFTER_GRAPH, include=AFTER_INCLUDE)
    assert run(mod).returncode == 0
    text = (mod / "common" / "national_focus" / "germany.include").read_text(encoding="utf-8")
    gate = (
        "      +modifier:\n"
        "        $ai_scenario_focus_gate_after(GER_anschluss)\n"
        "        factor(5)\n"
        "        is_live_scenario_driving_aggressor()\n"
    )
    assert gate in text
    assert "      +modifier:\n        $ai_scenario_focus_boost()\n" in text
    assert run(mod, "--check").returncode == 0
    assert run(mod).returncode == 0  # idempotent


def test_after_unknown_focus_fails() -> None:
    spec = AFTER_SPEC.replace('after = ["GER_anschluss"]', 'after = ["GER_nope"]')
    mod = make_mod({"axis_expansion.toml": spec}, graph=AFTER_GRAPH)
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "after focus" in r.stdout


def test_numberless_spec_emits_no_splices() -> None:
    spec = GOOD_SPEC.replace('status = "ready"', 'status = "draft"').replace("number = 1\n", "")
    mod = make_mod({"axis_expansion.toml": spec})
    assert run(mod).returncode == 0
    inc = (mod / "common" / "national_focus" / "germany.include").read_text(encoding="utf-8")
    assert "$ai_scenario_focus_boost" not in inc
    assert run(mod, "--check").returncode == 0


def test_check_mode_passes() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    r = run(mod, "--check")
    assert r.returncode == 0, r.stdout + r.stderr


def test_unknown_focus_fails_and_names_field() -> None:
    bad = GOOD_SPEC.replace("GER_demand_sudetenland", "GER_no_such_focus")
    mod = make_mod({"axis_expansion.toml": bad})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "GER_no_such_focus" in r.stdout


def test_missing_field_fails() -> None:
    bad = "\n".join(l for l in GOOD_SPEC.splitlines() if not l.startswith("status"))
    mod = make_mod({"axis_expansion.toml": bad})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "status" in r.stdout


def test_ladder_content_funcs_come_as_a_pair() -> None:
    bad = GOOD_SPEC.replace('peak_func = "sandbox_fire_axis_peak"\n', '')
    mod = make_mod({"axis_expansion.toml": bad})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "come as a pair" in r.stdout


def test_duplicate_id_fails() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    (mod / "docs" / "scenarios" / "axis_expansion.toml").rename(mod / "docs" / "scenarios" / "zz.toml")
    (mod / "docs" / "scenarios" / "axis_expansion.toml").write_text(GOOD_SPEC, encoding="utf-8")
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "duplicate" in r.stdout.lower()


def test_bad_key_fails() -> None:
    bad = GOOD_SPEC.replace('key = "axis"', 'key = "has space"')
    mod = make_mod({"axis_expansion.toml": bad})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "key must be an identifier" in r.stdout


def test_too_many_targets_fails() -> None:
    bad = GOOD_SPEC.replace('a = ["CZE", "POL"]', 'a = ["CZE", "POL", "FRA", "ENG", "SOV"]')
    mod = make_mod({"axis_expansion.toml": bad})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "derail arms cover 1-4" in r.stdout


def test_bad_target_tag_fails() -> None:
    bad = GOOD_SPEC.replace('"CZE", "POL"', '"CZE", "XX"')
    mod = make_mod({"axis_expansion.toml": bad})
    r = run(mod, "--vanilla-root", str(mod / "no-such-vanilla"))
    assert r.returncode == 1, r.stdout
    assert "XX" in r.stdout


def test_real_vanilla_spec_passes() -> None:
    mod = Path(__file__).resolve().parents[2]
    spec = mod / "docs" / "scenarios" / "axis_expansion.toml"
    if not spec.is_file():
        print("SKIP real spec: not a mod checkout")
        return
    r = run(mod, "--check")
    assert r.returncode == 0, r.stdout + r.stderr


VARIANT_GRAPH = """\
# GER_root

```mermaid
flowchart TD
    n1["GER_shared"]
    n2["GER_a1"]
    n3["GER_a2"]
    n4["GER_b1"]
    n5["GER_b2"]
    n1 --> n2
    n2 --> n3
    n1 --> n4
    n4 --> n5
```
"""

VARIANT_INCLUDE = """\
  focus[id = GER_shared]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_a1]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_a2]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_b1]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
  focus[id = GER_b2]:
    ai_will_do:
      +modifier:
        $ai_sandbox_modifier()
"""

VARIANT_SPEC = """\
id = "variant_probe"
number = 9
status = "draft"
aggressor = "GER"

targets = { a = ["CZE"], b = ["FRA"] }

notes = "Variant probe."

[ladder]
crises_at_month = 12
peak_at_month = 24

[joiners]
select = "top_n_by_scorer"
n = 2
invite_event = "sandbox_probe.4"

[[paths]]
variants = ["a"]
focuses = ["GER_a1", "GER_a2"]

[[paths]]
variants = ["b"]
focuses = ["GER_b1", "GER_b2"]
"""

THREE_SPEC = """\
id = "three_probe"
number = 9
status = "draft"
aggressor = "GER"

targets = { a = ["CZE"], b = ["FRA"], c = ["POL"] }

notes = "Three-variant probe."

[ladder]
crises_at_month = 12
peak_at_month = 24
crises_func = "sandbox_fire_probe_crises"
peak_func = "sandbox_fire_probe_peak"

[joiners]
select = "top_n_by_scorer"
n = 2
invite_event = "sandbox_probe.4"

[[paths]]
variants = ["a"]
focuses = ["GER_a1", "GER_a2"]

[[paths]]
variants = ["b", "c"]
focuses = ["GER_b1", "GER_b2"]
"""


def test_gated_boost_per_variant() -> None:
    mod = make_mod({"variant_probe.toml": VARIANT_SPEC}, graph=VARIANT_GRAPH,
                   include=VARIANT_INCLUDE, hsl=default_hsl(9))
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    inc = (mod / "common" / "national_focus" / "germany.include").read_text(encoding="utf-8")

    def block(fid):
        return inc.split(fid)[1].split("focus[id")[0]

    assert "$ai_scenario_focus_boost()" in block("GER_shared")
    assert "$ai_scenario_focus_boost_variant(0)" in block("GER_a1")
    assert "$ai_scenario_focus_boost_variant(0)" in block("GER_a2")
    assert "$ai_scenario_focus_boost_variant(1)" in block("GER_b1")
    assert "$ai_scenario_focus_boost_variant(1)" in block("GER_b2")
    assert "$ai_scenario_focus_boost_variant(1)" not in block("GER_a1")
    assert "$ai_scenario_focus_boost()" not in block("GER_a1").replace(
        "$ai_scenario_focus_boost_variant(0)", "")
    assert run(mod, "--check").returncode == 0


def test_boost_index_is_the_engine_index() -> None:
    # Keys that are not a, b, c: the boost must follow the sorted keys of
    # `targets`, as the engine code does, and not a letter table.
    spec = (THREE_SPEC
            .replace('targets = { a = ["CZE"], b = ["FRA"], c = ["POL"] }',
                     'targets = { west = ["CZE"], east = ["FRA"], south = ["POL"] }')
            .replace('variants = ["a"]', 'variants = ["west"]')
            .replace('variants = ["b", "c"]', 'variants = ["east", "south"]'))
    mod = make_mod({"three_probe.toml": spec}, graph=VARIANT_GRAPH,
                   include=VARIANT_INCLUDE, hsl=default_hsl(9))
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    # The engine's own key -> index pairing, read from the variant log lines.
    keys = {key: int(i) for i, key in re.findall(
        r"sandbox_target_variant == (\d+):\n\s*\$sandbox_log_sc\(sc_variant, (\w+)\)", gen)}
    assert keys == {"east": 0, "south": 1, "west": 2}, gen
    engine = {"FRA": keys["east"], "POL": keys["south"], "CZE": keys["west"]}
    inc = (mod / "common" / "national_focus" / "germany.include").read_text(encoding="utf-8")

    def gates(fid):
        block = inc.split(f"focus[id = {fid}]")[1].split("focus[id")[0]
        return sorted(int(i) for i in re.findall(r"_boost_variant\((\w+)\)", block))

    assert gates("GER_a1") == [engine["CZE"]], inc
    assert gates("GER_b1") == sorted([engine["FRA"], engine["POL"]]), inc


def test_letter_boost_is_replaced_and_build_is_stable() -> None:
    mod = make_mod({"variant_probe.toml": VARIANT_SPEC}, graph=VARIANT_GRAPH,
                   include=VARIANT_INCLUDE, hsl=default_hsl(9))
    assert run(mod).returncode == 0
    path = mod / "common" / "national_focus" / "germany.include"
    built = path.read_text(encoding="utf-8")
    path.write_text(built.replace("_variant(0)", "_variant(a)").replace("_variant(1)", "_variant(b)"),
                    encoding="utf-8")
    assert run(mod, "--check").returncode != 0
    assert run(mod).returncode == 0
    assert path.read_text(encoding="utf-8") == built
    assert run(mod).returncode == 0
    assert path.read_text(encoding="utf-8") == built


def test_variant_roll_is_moved_by_the_game_seed() -> None:
    b = _builder()
    names = {"roll_variant": "gen_probe_roll_variant"}
    body = b.render_roll_variant(names, 9, {"targets": {"a": ["CZE"], "b": ["FRA"], "c": ["POL"]}})
    assert [line.strip() for line in body[2:5]] == [
        "$sandbox_randi(variant_roll, 0, 2, global.sandbox_seed_variant)",
        "sc_variant_draw = sandbox_draw",
        "$sandbox_log_sc_rolls()",
    ], body
    # one variant still logs: the line also carries the draw of the arc
    single = b.render_roll_variant(names, 9, {"targets": {"a": ["CZE"]}})
    assert any("sc_rolls" in line for line in single), single


def test_three_variants_roll_and_tick() -> None:
    mod = make_mod({"three_probe.toml": THREE_SPEC}, graph=VARIANT_GRAPH,
                   include=VARIANT_INCLUDE, hsl=default_hsl(9))
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "$sandbox_randi(variant_roll, 0, 2, global.sandbox_seed_variant)" in gen
    assert "global.&sandbox_target_variant = 2" in gen
    assert "has_completed_focus(GER_a2)" in gen
    assert "has_completed_focus(GER_b2)" in gen
    assert "global.sandbox_scenario_arc_months >= 36" in gen
    assert "->is_ai(no)" not in gen


def test_uncovered_variant_fails() -> None:
    bad = THREE_SPEC.replace('targets = { a = ["CZE"], b = ["FRA"], c = ["POL"] }',
                             'targets = { a = ["CZE"], b = ["FRA"], c = ["POL"], d = ["ENG"] }')
    mod = make_mod({"three_probe.toml": bad}, graph=VARIANT_GRAPH,
                   include=VARIANT_INCLUDE, hsl=default_hsl(9))
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "covered by no path" in r.stdout


def test_unknown_path_variant_fails() -> None:
    bad = VARIANT_SPEC.replace('variants = ["a"]', 'variants = ["z"]', 1)
    mod = make_mod({"variant_probe.toml": bad}, graph=VARIANT_GRAPH,
                   include=VARIANT_INCLUDE, hsl=default_hsl(9))
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "not targets keys" in r.stdout


def test_tree_override_uses_named_graph_and_include() -> None:
    # Per-spec tree stem: the arc reads its named graph and splices its
    # named include, not the aggressor's default alias target (the Rt56
    # Hungary arc runs on hungary_wuw while vanilla Hungary uses hungary).
    spec = GOOD_SPEC.replace('key = "axis"', 'key = "axis"\ntree = "germany_alt"')
    mod = make_mod({"axis_expansion.toml": spec})
    (mod / "docs" / "gdd" / "National Focuses" / "germany.md").rename(
        mod / "docs" / "gdd" / "National Focuses" / "germany_alt.md")
    (mod / "common" / "national_focus" / "germany.include").rename(
        mod / "common" / "national_focus" / "germany_alt.include")
    (mod / "common" / "national_focus" / "germany.txt").rename(
        mod / "common" / "national_focus" / "germany_alt.txt")
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    inc = (mod / "common" / "national_focus" / "germany_alt.include").read_text(encoding="utf-8")
    assert "$ai_scenario_focus_boost()" in focus_block(inc, "GER_anschluss")
    assert run(mod, "--check").returncode == 0


def test_wuw_prefixed_focus_ids_pass_validation() -> None:
    # Rt56 wuw trees namespace their focuses wuw_<TAG>_...; the graph id
    # scan must see the whole id, not just the uppercase tail.
    graph = FORK_GRAPH.replace("GER_fork_", "wuw_GER_fork_")
    include = FORK_INCLUDE.replace("GER_fork_", "wuw_GER_fork_")
    spec = FORK_SPEC.replace("GER_fork_", "wuw_GER_fork_")
    mod = make_mod({"fork_probe.toml": spec}, graph=graph, include=include,
                   hsl=default_hsl(9))
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    inc = (mod / "common" / "national_focus" / "germany.include").read_text(encoding="utf-8")
    assert "$ai_scenario_focus_boost()" in focus_block(inc, "wuw_GER_fork_a")
    assert run(mod, "--check").returncode == 0


def test_colombia_graph_alias() -> None:
    # COL has no col.md graph: the alias resolves the colombia stem for
    # both the graph read and the splice include (Rt56 Gran Colombia).
    graph = GRAPH.replace("GER_", "COL_")
    include = INCLUDE.replace("GER_", "COL_")
    spec = GOOD_SPEC.replace('aggressor = "GER"', 'aggressor = "COL"').replace("GER_", "COL_")
    mod = make_mod({"axis_expansion.toml": spec}, graph=graph, include=include)
    (mod / "docs" / "gdd" / "National Focuses" / "germany.md").rename(
        mod / "docs" / "gdd" / "National Focuses" / "colombia.md")
    (mod / "common" / "national_focus" / "germany.include").rename(
        mod / "common" / "national_focus" / "colombia.include")
    (mod / "common" / "national_focus" / "germany.txt").rename(
        mod / "common" / "national_focus" / "colombia.txt")
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    inc = (mod / "common" / "national_focus" / "colombia.include").read_text(encoding="utf-8")
    assert "$ai_scenario_focus_boost()" in focus_block(inc, "COL_anschluss")
    assert run(mod, "--check").returncode == 0


def test_yugoslavia_graph_alias() -> None:
    # YUG has no yug.md graph: the alias resolves the yugoslavia stem
    # for both the graph read and the splice include (Rt56 Greater
    # Yugoslavia arc).
    graph = GRAPH.replace("GER_", "YUG_")
    include = INCLUDE.replace("GER_", "YUG_")
    spec = GOOD_SPEC.replace('aggressor = "GER"', 'aggressor = "YUG"').replace("GER_", "YUG_")
    mod = make_mod({"axis_expansion.toml": spec}, graph=graph, include=include)
    (mod / "docs" / "gdd" / "National Focuses" / "germany.md").rename(
        mod / "docs" / "gdd" / "National Focuses" / "yugoslavia.md")
    (mod / "common" / "national_focus" / "germany.include").rename(
        mod / "common" / "national_focus" / "yugoslavia.include")
    (mod / "common" / "national_focus" / "germany.txt").rename(
        mod / "common" / "national_focus" / "yugoslavia.txt")
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    inc = (mod / "common" / "national_focus" / "yugoslavia.include").read_text(encoding="utf-8")
    assert "$ai_scenario_focus_boost()" in focus_block(inc, "YUG_anschluss")
    assert run(mod, "--check").returncode == 0


def test_saudi_arabia_graph_alias() -> None:
    # SAU has no sau.md graph: the alias resolves the saudi_arabia stem
    # for both the graph read and the splice include (Rt56 Arabian
    # Expansion arc).
    graph = GRAPH.replace("GER_", "SAU_")
    include = INCLUDE.replace("GER_", "SAU_")
    spec = GOOD_SPEC.replace('aggressor = "GER"', 'aggressor = "SAU"').replace("GER_", "SAU_")
    mod = make_mod({"axis_expansion.toml": spec}, graph=graph, include=include)
    (mod / "docs" / "gdd" / "National Focuses" / "germany.md").rename(
        mod / "docs" / "gdd" / "National Focuses" / "saudi_arabia.md")
    (mod / "common" / "national_focus" / "germany.include").rename(
        mod / "common" / "national_focus" / "saudi_arabia.include")
    (mod / "common" / "national_focus" / "germany.txt").rename(
        mod / "common" / "national_focus" / "saudi_arabia.txt")
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    inc = (mod / "common" / "national_focus" / "saudi_arabia.include").read_text(encoding="utf-8")
    assert "$ai_scenario_focus_boost()" in focus_block(inc, "SAU_anschluss")
    assert run(mod, "--check").returncode == 0


def test_tree_non_string_fails() -> None:
    bad = GOOD_SPEC.replace('key = "axis"', 'key = "axis"\ntree = 9')
    mod = make_mod({"axis_expansion.toml": bad})
    r = run(mod)
    assert r.returncode == 1, r.stdout
    assert "tree" in r.stdout


OR_TREE = """\
focus_tree = {
\tfocus = {
\t\tid = GER_remilitarize_the_rhineland
\t}
\tfocus = {
\t\tid = GER_left
\t\tprerequisite = { focus = GER_remilitarize_the_rhineland }
\t\tmutually_exclusive = { focus = GER_no_left }
\t}
\tfocus = {
\t\tid = GER_right
\t\tprerequisite = { focus = GER_remilitarize_the_rhineland }
\t\tmutually_exclusive = { focus = GER_no_right }
\t}
\tfocus = {
\t\tid = GER_anschluss
\t\tlog = "a # inside a string is not a comment }"
\t\tprerequisite = { focus = GER_left focus = GER_right }
\t}
\tfocus = {
\t\tid = GER_demand_sudetenland
\t\tprerequisite = { focus = GER_anschluss }
\t\tmutually_exclusive = { focus = GER_other_end }
\t}
\tfocus = { id = GER_no_left }
\tfocus = { id = GER_no_right }
\tfocus = { id = GER_other_end }
}
"""


def _builder():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_scenario_catalog
    return build_scenario_catalog


def test_closing_sets_follow_and_or_prerequisites() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC}, tree=OR_TREE)
    b = _builder()
    tree = b.load_tree(mod / "common" / "national_focus" / "germany.txt")
    sets = b.closing_sets(tree, ["GER_demand_sudetenland"])
    # One direct fork closes alone; an OR block needs both alternatives closed.
    assert sets == [frozenset({"GER_other_end"}), frozenset({"GER_no_left", "GER_no_right"})], sets


def test_closed_path_gates_eligibility() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC}, tree=OR_TREE)
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert ("      if GER->sandbox_axis_path_closed():\n"
            "        $sandbox_log_sc(sc_skip, axis)\n"
            "      else:\n"
            "        sandbox_variant_dead = 0\n") in gen, gen
    triggers = (mod / "common" / "scripted_triggers" / "99_sandbox_scenario_path_gen.hsl").read_text(encoding="utf-8")
    assert "focus = GER_other_end\n      progress > 0" in triggers, triggers
    assert "    AND:\n      OR:\n        has_completed_focus(GER_no_left)" in triggers, triggers
    assert run(mod, "--check").returncode == 0


def test_open_tree_has_no_path_gate() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "path_closed" not in gen and "gen_scenario_release_grants" not in gen


def test_stale_path_triggers_fail_check() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC}, tree=OR_TREE)
    assert run(mod).returncode == 0
    path = mod / "common" / "scripted_triggers" / "99_sandbox_scenario_path_gen.hsl"
    path.write_text("# edited\n", encoding="utf-8")
    r = run(mod, "--check")
    assert r.returncode == 1 and "stale generated path triggers" in r.stdout, r.stdout


GRANT_SPEC = GOOD_SPEC.replace(
    "[ladder]",
    '[grant]\nflags = ["GER_old_officers_back"]\nkeep_if_started = "GER_anschluss"\n\n[ladder]')


def test_grant_sets_and_releases_flag() -> None:
    hsl = default_hsl() + "sandbox_scenario_tick():\n  gen_scenario_release_grants()\n"
    mod = make_mod({"axis_expansion.toml": GRANT_SPEC}, hsl=hsl)
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "    if not has_country_flag(GER_old_officers_back):\n      set_country_flag(GER_old_officers_back)" in gen, gen
    assert "not sandbox_axis_grant_kept():\n        clr_country_flag(GER_old_officers_back)" in gen, gen


def test_grant_without_hand_hook_fails() -> None:
    mod = make_mod({"axis_expansion.toml": GRANT_SPEC})
    r = run(mod)
    assert r.returncode == 1 and "is never called" in r.stdout, r.stdout


def test_grant_keep_focus_outside_tree_fails() -> None:
    spec = GRANT_SPEC.replace('keep_if_started = "GER_anschluss"', 'keep_if_started = "GER_elsewhere"')
    r = run(make_mod({"axis_expansion.toml": spec}))
    assert r.returncode == 1 and "grant.keep_if_started" in r.stdout, r.stdout


def test_grant_with_hold_gate_fails() -> None:
    spec = GRANT_SPEC.replace(
        "[ladder]",
        '[gate]\nhold_ideology = "neutrality"\nhold_focus = "GER_anschluss"\nhold_max_months = 30\nhold_reason = "no_regime_change"\n\n[ladder]')
    r = run(make_mod({"axis_expansion.toml": spec}))
    assert r.returncode == 1 and "cannot be combined with a hold gate" in r.stdout, r.stdout


def test_grant_with_support_hold_fails() -> None:
    spec = GRANT_SPEC.replace("[ladder]", f"[gate]\n{SUPPORT_HOLD}\n\n[ladder]")
    r = run(make_mod({"axis_expansion.toml": spec}))
    assert r.returncode == 1 and "cannot be combined with a hold gate" in r.stdout, r.stdout


# The last key focus needs GER_x, which excludes an earlier key focus.
CONTRADICTORY_TREE = """\
focus_tree = {
\tfocus = { id = GER_remilitarize_the_rhineland }
\tfocus = {
\t\tid = GER_anschluss
\t\tprerequisite = { focus = GER_remilitarize_the_rhineland }
\t}
\tfocus = {
\t\tid = GER_x
\t\tmutually_exclusive = { focus = GER_anschluss }
\t}
\tfocus = { id = GER_y }
\tfocus = {
\t\tid = GER_demand_sudetenland
\t\tprerequisite = { focus = GER_anschluss }
\t\tprerequisite = { focus = GER_x }
\t}
}
"""


def test_contradictory_path_fails() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    (mod / "common" / "national_focus" / "germany.txt").write_text(CONTRADICTORY_TREE, encoding="utf-8")
    (mod / "docs" / "gdd" / "National Focuses" / "germany.md").write_text(
        graph_from_tree(CONTRADICTORY_TREE), encoding="utf-8")
    for extra in ((), ("--check",)):
        r = run(mod, *extra)
        assert r.returncode == 1, r.stdout + r.stderr
        assert "contradictory path in variant a: GER_demand_sudetenland" in r.stdout, r.stdout


def test_contradiction_avoided_by_or_alternative_passes() -> None:
    tree = CONTRADICTORY_TREE.replace("prerequisite = { focus = GER_x }",
                                      "prerequisite = { focus = GER_x focus = GER_y }")
    r = run(make_mod({"axis_expansion.toml": GOOD_SPEC}, tree=tree))
    assert r.returncode == 0, r.stdout + r.stderr


def test_grant_of_two_flags_releases_both() -> None:
    spec = GRANT_SPEC.replace('["GER_old_officers_back"]', '["GER_old_officers_back", "GER_crisis_over"]')
    hsl = default_hsl() + "sandbox_scenario_tick():\n  gen_scenario_release_grants()\n"
    mod = make_mod({"axis_expansion.toml": spec}, hsl=hsl)
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    for flag in ("GER_old_officers_back", "GER_crisis_over"):
        assert f"      set_country_flag({flag})" in gen, gen
        assert f"        clr_country_flag({flag})" in gen, gen


def test_grant_without_flags_fails() -> None:
    spec = GRANT_SPEC.replace('["GER_old_officers_back"]', "[]")
    r = run(make_mod({"axis_expansion.toml": spec}))
    assert r.returncode == 1 and "grant.flags" in r.stdout, r.stdout


def available_tree(available: str) -> str:
    """The plain fixture tree with an `available` block on the last key focus."""
    tree = tree_from_graph(GRAPH)
    head = "\t\tid = GER_demand_sudetenland\n"
    assert head in tree
    return tree.replace(head, f"{head}\t\tavailable = {{ {available} }}\n")


def path_triggers(mod: Path) -> str:
    path = mod / "common" / "scripted_triggers" / "99_sandbox_scenario_path_gen.hsl"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def test_available_exclusion_closes_path() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC}, tree=available_tree(
        "NOT = { has_completed_focus = GER_review } custom_trigger_tooltip = { tooltip = x "
        "NOT = { OR = { has_completed_focus = GER_retreat has_war = yes } } }"))
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    triggers = path_triggers(mod)
    for focus in ("GER_review", "GER_retreat"):
        assert f"        has_completed_focus({focus})" in triggers, triggers
    # A focus already completed closes nothing.
    assert "      not has_completed_focus(GER_demand_sudetenland)" in triggers, triggers


def test_conditional_exclusion_closes_nothing() -> None:
    for available in (
            "OR = { NOT = { has_completed_focus = GER_review } has_war = yes }",
            "if = { limit = { has_war = yes } NOT = { has_completed_focus = GER_review } }",
            "NOT = { AND = { has_completed_focus = GER_review has_war = yes } }",
            "CZE = { NOT = { has_completed_focus = CZE_review } }",
            "has_completed_focus = GER_anschluss"):
        mod = make_mod({"axis_expansion.toml": GOOD_SPEC}, tree=available_tree(available))
        r = run(mod)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "path_closed" not in path_triggers(mod), (available, path_triggers(mod))


def test_exclusion_of_an_earlier_key_focus_is_no_contradiction() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC},
                   tree=available_tree("NOT = { has_completed_focus = GER_anschluss }"))
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr


SKIP_SPEC = GOOD_SPEC.replace("[ladder]", 'skip_if = "sandbox_axis_lost"\n\n[ladder]')


def add_trigger(mod: Path, name: str) -> None:
    folder = mod / "common" / "scripted_triggers"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "99_hand.hsl").write_text(f"{name}:\n  has_war(yes)\n", encoding="utf-8")


def test_skip_if_gates_eligibility() -> None:
    mod = make_mod({"axis_expansion.toml": SKIP_SPEC})
    add_trigger(mod, "sandbox_axis_lost")
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert ("      if GER->sandbox_axis_lost():\n"
            "        $sandbox_log_sc(sc_skip, axis)\n"
            "      else:\n"
            "        sandbox_variant_dead = 0\n") in gen, gen
    assert run(mod, "--check").returncode == 0


def test_skip_if_joins_the_closed_path_test() -> None:
    mod = make_mod({"axis_expansion.toml": SKIP_SPEC}, tree=OR_TREE)
    add_trigger(mod, "sandbox_axis_lost")
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert "      if GER->sandbox_axis_path_closed() or GER->sandbox_axis_lost():\n" in gen, gen


def test_skip_if_without_the_trigger_fails() -> None:
    r = run(make_mod({"axis_expansion.toml": SKIP_SPEC}))
    assert r.returncode == 1 and "is not defined" in r.stdout, r.stdout


def reasons_spec(table: str) -> str:
    return GOOD_SPEC.replace('notes = "Rationale."', f'notes = "Rationale."\n\n[skip_reasons]\n{table}')


def test_skip_reasons_log_their_own_line_in_order() -> None:
    mod = make_mod({"axis_expansion.toml": reasons_spec('rule = "sandbox_axis_lost"\nslots = "sandbox_axis_full"')})
    folder = mod / "common" / "scripted_triggers"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "99_hand.hsl").write_text("sandbox_axis_lost:\n  has_war(yes)\nsandbox_axis_full:\n  has_war(yes)\n",
                                        encoding="utf-8")
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert ("      $sandbox_log_sc(sc_skip_civil_war, axis)\n"
            "    elif GER->sandbox_axis_lost():\n"
            "      $sandbox_log_sc(sc_skip_rule, axis)\n"
            "    elif GER->sandbox_axis_full():\n"
            "      $sandbox_log_sc(sc_skip_slots, axis)\n"
            "    else:\n") in gen, gen
    assert run(mod, "--check").returncode == 0


def test_skip_reasons_without_the_trigger_fails() -> None:
    r = run(make_mod({"axis_expansion.toml": reasons_spec('rule = "sandbox_axis_lost"')}))
    assert r.returncode == 1 and "skip_reasons trigger" in r.stdout, r.stdout


def test_skip_reasons_label_in_use_fails() -> None:
    mod = make_mod({"axis_expansion.toml": reasons_spec('targets = "sandbox_axis_lost"')})
    add_trigger(mod, "sandbox_axis_lost")
    r = run(mod)
    assert r.returncode == 1 and "already in use" in r.stdout, r.stdout


# The pool gate's dead-target block, run against a fake world. What "dead" means
# is read from the macro the gate and the derail arms share.
MACROS = TOOL.parents[1] / "common" / "macros.hml"
DEAD_TERMS = {
    "not country_exists(_t_)": "gone",
    "_t_->is_subject_of(_agg_)": "subject",
    "_t_->is_in_faction_with(_agg_)": "faction",
}


def dead_states() -> set[str]:
    m = re.search(r"^macro sandbox_count_dead_target\(_agg_, _t_\):\n  if (.*):\n    sandbox_dead_targets \+= 1$",
                  MACROS.read_text(encoding="utf-8"), re.M)
    assert m, "sandbox_count_dead_target() not found"
    return {DEAD_TERMS[term] for term in m.group(1).split(" or ")}


def draw(world: dict[str, str], spec: str = GOOD_SPEC) -> tuple[bool, list[str]]:
    """(arc entered the pool, skip events logged) for countries in `world` states."""
    mod = make_mod({"axis_expansion.toml": spec})
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    lines = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8").splitlines()
    start = lines.index("gen_axis_expansion_eligible():") + 2  # past the gate line
    body = lines[start:lines.index("", start)]
    dead, counts, logged, pool = dead_states(), {}, [], []
    taken: dict[int, bool] = {}
    skip_below = None
    for line in body:
        pad, stmt = len(line) - len(line.lstrip()), line.strip()
        if skip_below is not None and pad > skip_below:
            continue
        skip_below = None
        if m := re.match(r"if (\w+) == (\d+):$", stmt):
            taken[pad] = counts[m[1]] == int(m[2])
            skip_below = None if taken[pad] else pad
        elif stmt == "if GER->has_capitulated():":
            taken[pad] = world.get("GER", "").startswith("capitulated")
            skip_below = None if taken[pad] else pad
        elif stmt == "elif GER->is_subject():":
            run_arm = not taken[pad] and world.get("GER") == "subject"
            taken[pad] = taken[pad] or run_arm
            skip_below = None if run_arm else pad
        elif stmt == "elif GER->sandbox_in_civil_war():":
            run_arm = not taken[pad] and world.get("GER", "").endswith("civil_war")
            taken[pad] = taken[pad] or run_arm
            skip_below = None if run_arm else pad
        elif stmt == "else:":
            skip_below = pad if taken[pad] else None
        elif m := re.match(r"(\w+) = (\d+)$", stmt):
            counts[m[1]] = int(m[2])
        elif m := re.match(r"\$sandbox_count_dead_target\(GER, (\w+)\)$", stmt):
            counts["sandbox_dead_targets"] += world.get(m[1]) in dead
        elif m := re.match(r"\$sandbox_log_sc\((\w+), axis\)$", stmt):
            logged.append(m[1])
        else:
            assert stmt == "eligible[].add(1)", stmt
            pool.append(1)
    return bool(pool), logged


def test_one_dead_variant_keeps_the_arc_out() -> None:
    for world in ({"CZE": "gone", "POL": "gone"}, {"FRA": "gone", "ENG": "gone"}):
        assert draw(world) == (False, ["sc_skip_targets"]), world


def test_one_living_target_per_variant_is_enough() -> None:
    assert draw({}) == (True, [])
    assert draw({"CZE": "gone", "ENG": "subject"}) == (True, [])


def test_subject_or_faction_member_counts_as_dead() -> None:
    for world in ({"CZE": "subject", "POL": "faction"}, {"FRA": "faction", "ENG": "subject"},
                  {"CZE": "gone", "POL": "subject"}):
        assert draw(world) == (False, ["sc_skip_targets"]), world


def test_derail_arms_count_with_the_shared_dead_test() -> None:
    text = MACROS.read_text(encoding="utf-8")
    for n in range(1, 5):
        arm = text.split(f"macro sandbox_check_targets_derail{n}(")[1].split("\n\n")[0]
        assert arm.count("$sandbox_count_dead_target(") == n, arm
        assert "is_subject_of" not in arm and "is_in_faction_with" not in arm, arm


def test_closed_path_logs_no_dead_target_skip() -> None:
    mod = make_mod({"axis_expansion.toml": SKIP_SPEC})
    add_trigger(mod, "sandbox_axis_lost")
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    body = gen.split("gen_axis_expansion_eligible():\n")[1].split("\n\n")[0].splitlines()
    # The dead-target test lives wholly under the `else:` of the other skip.
    inner = body[body.index("    else:") + 1:]
    assert [l for l in inner if not l.startswith("        ")] == [
        "      if GER->sandbox_axis_lost():", "      else:"], body


# The rival seeding of an arc (scenario-engine-regressions/86), run from the
# engine and macro sources against a fake world. set_rival(), clear_rival() and
# $add_rivalry are modelled; everything that picks a slot is interpreted.
ENGINE = TOOL.parents[1] / "common" / "scripted_effects" / "99_sandbox_engine.hsl"
TRIGGERS = TOOL.parents[1] / "common" / "scripted_triggers" / "99_sandbox_engine_triggers.hsl"


@functools.lru_cache(maxsize=None)
def source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@functools.lru_cache(maxsize=None)
def hsl_block(text: str, header: str) -> list:
    """The body under `header` as a tree of (statement, children)."""
    body = text.split(header + "\n", 1)[1]
    root: list = []
    stack = [(0, root)]
    for raw in body.splitlines():
        code = raw.split("#")[0].rstrip()
        if not code:
            continue
        pad = len(code) - len(code.lstrip())
        if pad == 0:
            break
        while pad <= stack[-1][0]:
            stack.pop()
        node = (code.strip(), [])
        stack[-1][1].append(node)
        stack.append((pad, node[1]))
    return root


@functools.lru_cache(maxsize=None)
def hsl_macro(text: str, name: str, args: tuple) -> list:
    """The body of macro `name` with `args` substituted."""
    head = re.search(rf"^macro {name}\((.*)\):$", text, re.M)
    text = text[head.start():]
    for param, arg in zip(head[1].split(", "), args):
        text = re.sub(rf"(?<![A-Za-z0-9]){param}(?![A-Za-z0-9])", arg, text)
    return hsl_block(text, text.split("\n", 1)[0])


class Seeding:
    def __init__(self, slots, targets, dead) -> None:
        self.engine, self.macros = source(ENGINE), source(MACROS)
        self.rivals = [tag for tag, _ in slots]
        self.rivalry = [value for _, value in slots]
        self.targets, self.dead = list(targets), dead
        self.temps: dict = {}
        self.arrays: dict = {}
        self.scopes = ["AGG"]
        self.removed: list[str] = []
        self.written: list[str] = []
        self.run(hsl_block(self.engine, "sandbox_seed_from_targets():"))

    def value(self, expr: str):
        expr = expr.strip()
        if " - " in expr:
            left, right = expr.split(" - ")
            return self.value(left) - self.value(right)
        if re.fullmatch(r"-?\d+", expr):
            return int(expr)
        if expr == "PREV":
            return self.scopes[-2]
        if expr == "THIS":
            return self.scopes[-1]
        if expr.startswith("var:"):
            return self.value(expr[4:])
        if m := re.fullmatch(r"(rivals|rivalry)\[(\d)\]", expr):
            return getattr(self, m[1])[int(m[2])]
        if m := re.fullmatch(r"global\.sandbox_targets\[(\d)\]", expr):
            return self.targets[int(m[1])] if int(m[1]) < len(self.targets) else 0
        if re.fullmatch(r"[A-Z][A-Z0-9]{2}", expr):
            return expr
        return self.temps.get(expr, 0)

    def test(self, cond: str) -> bool:
        if " or " in cond:
            return any(self.test(part) for part in cond.split(" or "))
        if cond.startswith("not "):
            return not self.test(cond[4:])
        if m := re.fullmatch(r"(\S+) in (\S+)\[\]", cond):
            pool = self.rivals if m[2] == "rivals" else self.arrays.get(m[2], [])
            return self.value(m[1]) in pool
        if m := re.fullmatch(r"country_exists\((\S+)\)", cond):
            return self.dead.get(self.value(m[1])) != "gone"
        if m := re.fullmatch(r"(\S+)->(is_subject_of|is_in_faction_with)\((\w+)\)", cond):
            country, other = self.value(m[1]), m[3]
            assert other == "PREV" and self.scopes[-1] == "AGG", cond
            return self.dead.get(country) == {"is_subject_of": "subject",
                                              "is_in_faction_with": "faction"}[m[2]]
        left, op, right = re.fullmatch(r"(.+?) (==|!=|<|>) (.+)", cond).groups()
        a, b = self.value(left), self.value(right)
        return {"==": a == b, "!=": a != b, "<": op == "<" and a < b,
                ">": op == ">" and a > b}[op]

    def clear_rival(self) -> None:
        slot = self.temps["rival_slot"]
        if self.rivals[slot] != 0:
            self.removed.append(self.rivals[slot])
            self.rivals[slot], self.rivalry[slot] = 0, 0

    def set_rival(self) -> None:
        slot, tag = self.temps["rival_slot"], self.temps["rival_tag"]
        if all(self.rivals[i] != tag for i in range(3) if i != slot):
            assert self.rivals[slot] == 0, f"{tag} written over {self.rivals[slot]}"
            self.rivals[slot], self.rivalry[slot] = tag, self.temps["rival_intensity"]
            self.written.append(tag)

    def call(self, name: str, args: list[str]) -> None:
        if name == "add_rivalry":
            slot = int(args[0])
            self.rivalry[slot] = max(0, min(100, self.rivalry[slot] + self.value(args[1])))
            self.written.append(self.rivals[slot])
        elif not name.startswith("sandbox_log"):
            self.run(hsl_macro(self.macros, name, tuple(args)))

    def run(self, nodes: list) -> None:
        taken = False
        for stmt, children in nodes:
            if m := re.fullmatch(r"(if|elif) (.+):", stmt):
                if m[1] == "if":
                    taken = False
                if not taken and self.test(m[2]):
                    taken = True
                    self.run(children)
            elif stmt == "else:":
                if not taken:
                    self.run(children)
            elif m := re.fullmatch(r"for (\w+), _ in global\.sandbox_targets\[\]:", stmt):
                for target in self.targets:
                    self.temps[m[1]] = target
                    self.run(children)
            elif stmt.endswith(":"):
                self.scopes.append(self.value(stmt[:-1]))
                self.run(children)
                self.scopes.pop()
            elif m := re.fullmatch(r"\$(\w+)\((.*)\)", stmt):
                self.call(m[1], [a.strip() for a in m[2].split(",") if a.strip()])
            elif stmt in ("clear_rival()", "set_rival()"):
                getattr(self, stmt[:-2])()
            elif m := re.fullmatch(r"(\w+)\[\]\.clear\(\)", stmt):
                self.arrays[m[1]] = []
            elif m := re.fullmatch(r"(\w+)\[\]\.add\((\w+)\)", stmt):
                self.arrays[m[1]].append(self.value(m[2]))
            elif m := re.fullmatch(r"(\w+) (\+?=) (.+)", stmt):
                value = self.value(m[3])
                self.temps[m[1]] = self.temps[m[1]] + value if m[2] == "+=" else value
            else:
                assert stmt.startswith(("global.&", "&scenario_enemies", "add_war_support(")), stmt


def test_arc_target_never_loses_its_slot() -> None:
    import itertools

    old = {0: 0, "AAA": 40, "BBB": 90}
    targets = ["T01", "T02", "T03"]
    for n in (1, 2, 3):
        arc = targets[:n]
        holders = [0, "AAA", "BBB", *arc]
        for s0, s1, s2 in itertools.product([0, "CCC", *arc], holders, holders):
            if len({t for t in (s0, s1, s2) if t}) != len([t for t in (s0, s1, s2) if t]):
                continue
            slots = [(t, old.get(t, 50)) for t in (s0, s1, s2)]
            for fates in itertools.product(["", "gone", "subject", "faction"], repeat=n):
                dead = {t: f for t, f in zip(arc, fates) if f}
                got = Seeding(slots, arc, dead)
                case = (slots, arc, dead, got.rivals)
                living = [t for t in arc if t not in dead]
                new = [t for t in living if t not in (s0, s1, s2)]
                room = sum(t not in living for t in (s1, s2))
                for i, tag in enumerate((s0, s1, s2)):
                    if tag in living:
                        assert got.rivals[i] == tag and got.rivalry[i] == max(slots[i][1], 65), case
                assert [t for t in new if t in got.rivals] == new[:room], case
                assert not set(got.removed) & set(living), case
                assert not set(got.written) & set(dead), case
                # Only as many holders as needed make way, the weaker one first.
                gone = max(0, len(new[:room]) - (s1, s2).count(0))
                assert len(got.removed) == gone, case
                if gone == 1 and room == 2 and s1 and s2:
                    weaker = s1 if slots[1][1] <= slots[2][1] else s2
                    assert got.removed == [weaker], case


def test_capitulated_aggressor_keeps_the_arc_out() -> None:
    assert draw({"GER": "capitulated"}) == (False, ["sc_skip_capitulated"])
    # Only the first reason is logged when the targets are dead too.
    world = {"GER": "capitulated", "CZE": "gone", "POL": "gone"}
    assert draw(world) == (False, ["sc_skip_capitulated"])


def test_capitulated_aggressor_logs_no_closed_path_skip() -> None:
    mod = make_mod({"axis_expansion.toml": SKIP_SPEC})
    add_trigger(mod, "sandbox_axis_lost")
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    body = gen.split("gen_axis_expansion_eligible():\n")[1].split("\n\n")[0].splitlines()
    assert [l for l in body if l.startswith("    ") and not l.startswith("      ")] == [
        "    if GER->has_capitulated():", "    elif GER->is_subject():", "    elif GER->sandbox_in_civil_war():",
        "    else:"], body


def test_aggressor_in_a_civil_war_keeps_the_arc_out() -> None:
    assert draw({"GER": "civil_war"}) == (False, ["sc_skip_civil_war"])
    # Only the first reason is logged when the targets are dead too.
    world = {"GER": "civil_war", "CZE": "gone", "POL": "gone"}
    assert draw(world) == (False, ["sc_skip_civil_war"])
    assert draw({"GER": "capitulated_in_civil_war"}) == (False, ["sc_skip_capitulated"])
    # No state is kept: once the war is over the next draw takes the arc.
    assert draw({}) == (True, [])


def test_civil_war_gate_stays_out_of_the_pin_and_the_derail() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    blocks = {b.split("\n", 1)[0]: b for b in gen.split("\n\n")}
    with_gate = [head for head, b in blocks.items() if "sandbox_in_civil_war" in b]
    assert with_gate == ["gen_axis_expansion_eligible():"], with_gate
    # The pool loses the arc and nothing else changes: the arm adds no state.
    arm = blocks["gen_axis_expansion_eligible():"].split("    elif GER->sandbox_in_civil_war():\n")[1]
    assert arm.split("\n    else:")[0].strip() == "$sandbox_log_sc(sc_skip_civil_war, axis)", arm


def test_civil_war_label_is_reserved() -> None:
    mod = make_mod({"axis_expansion.toml": reasons_spec('civil_war = "sandbox_axis_lost"')})
    add_trigger(mod, "sandbox_axis_lost")
    r = run(mod)
    assert r.returncode == 1 and "already in use" in r.stdout, r.stdout


def test_derail_and_gate_share_the_capitulated_test() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    gen = (mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    derail = re.search(r"^  elif (.*):\n.*\n    \$sandbox_log_sc\(sc_derail, ger_capitulated\)$", gen, re.M)
    gate = re.search(r"^    if (.*):\n      \$sandbox_log_sc\(sc_skip_capitulated, axis\)$", gen, re.M)
    # the derail also reads the memory of a defeat whose peace came early
    assert derail and gate and derail[1] == gate[1] + " or global.sandbox_scenario_capitulated == 1", gen
    # One spelling in the builder, so neither side can change alone.
    assert TOOL.read_text(encoding="utf-8").count("has_capitulated()") == 1


def evaluate(condition: str, facts: set[str]) -> bool:
    """An `if` line of generated or core HSL: `or` of `and` of terms, each true
    when it is listed in `facts`."""
    def term(text: str) -> bool:
        return not term(text[4:]) if text.startswith("not ") else text in facts
    return any(all(term(t) for t in part.split(" and ")) for part in condition.split(" or "))


def run_block(nodes: list, facts: set[str], state: dict[str, int], logged: list[str]) -> None:
    """Interpret a derail block: the if chains, the global counters and the log."""
    taken = False
    for stmt, children in nodes:
        now = facts | {f"global.{name} == {value}" for name, value in state.items()}
        now |= {f"global.{name} < 3" for name, value in state.items() if value < 3}
        now |= {f"global.{name} >= 30" for name, value in state.items() if value >= 30}
        if m := re.match(r"(if|elif) (.*):$", stmt):
            taken = taken and m[1] == "elif"
            if not taken and evaluate(m[2], now):
                taken = True
                run_block(children, facts, state, logged)
        elif stmt == "else:":
            if not taken:
                run_block(children, facts, state, logged)
        elif m := re.match(r"global\.&(\w+) (\+?=) (\d+)$", stmt):
            state[m[1]] = int(m[3]) + (state[m[1]] if m[2] == "+=" else 0)
        elif m := re.match(r"\$sandbox_log_sc\(sc_derail, (\w+)\)$", stmt):
            logged.append(m[1])


GOVERNMENT = "GER->has_government(neutrality)"
SPENT = "GER->has_completed_focus(GER_government)"


def tick(gen: str, facts: set[str], **start: int) -> tuple[list[str], dict[str, int]]:
    """One monthly derail pass of the held arc for an existing GER."""
    state = dict.fromkeys(("sandbox_scenario_phase", "sandbox_scenario_hold_months", "sandbox_scenario_arc_months",
                           "sandbox_scenario_had_government", "sandbox_scenario_capitulated",
                           "sandbox_target_variant"), 0)
    state.update({f"sandbox_scenario_{name}": value for name, value in start.items()})
    logged: list[str] = []
    run_block(hsl_block(gen, "gen_axis_expansion_derail():"), facts | {"country_exists(GER)"}, state, logged)
    return logged, state


def test_defeated_or_subject_aggressor_ends_the_arc_first() -> None:
    gen, _triggers, _mod = _build_held()
    assert tick(gen, {GOVERNMENT})[0] == []
    assert tick(gen, {GOVERNMENT}, capitulated=1)[0] == ["ger_capitulated"]
    assert tick(gen, {GOVERNMENT, "GER->has_capitulated()"})[0] == ["ger_capitulated"]
    assert tick(gen, {GOVERNMENT, "GER->is_subject()"})[0] == ["ger_subject"]
    # a puppet that lost the government logs why it ended, not path_closed
    assert tick(gen, {SPENT, "GER->is_subject()"}, had_government=1)[0] == ["ger_subject"]
    # the same without a hold
    plain = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(plain).returncode == 0
    text = (plain / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl").read_text(encoding="utf-8")
    assert tick(text, {"GER->is_subject()"})[0] == ["ger_subject"]
    assert tick(text, set(), capitulated=1)[0] == ["ger_capitulated"]


def test_spent_hold_focus_ends_an_arc_that_lost_the_government() -> None:
    gen, _triggers, _mod = _build_held()
    assert tick(gen, {SPENT}, had_government=1)[0] == ["path_closed"]
    assert tick(gen, {SPENT})[0] == []  # not had yet: waits as before
    assert tick(gen, set(), had_government=1)[0] == []
    assert tick(gen, {SPENT, GOVERNMENT}, had_government=1)[0] == []


def test_civil_war_makes_the_spent_focus_wait_and_end_it_after() -> None:
    gen, _triggers, _mod = _build_held()
    logged, state = tick(gen, {SPENT, "GER->sandbox_in_civil_war()"}, had_government=1)
    assert logged == [] and state["sandbox_scenario_had_government"] == 1, state
    logged, state = tick(gen, {SPENT}, had_government=state["sandbox_scenario_had_government"],
                         hold_months=state["sandbox_scenario_hold_months"])
    assert logged == ["path_closed"] and state["sandbox_scenario_phase"] == 3, state


def live_triggers(country: set[str]) -> set[str]:
    """The `is_live_scenario_*` calls of core that hold for a country, read from
    the trigger bodies: each line of a body has to be among its facts."""
    return {f"{name}()" for name in ("is_live_scenario_aggressor", "is_live_scenario_driving_aggressor")
            if all(stmt in country for stmt, _ in hsl_block(source(TRIGGERS), f"{name}:"))}


def live_countries() -> tuple[set[str], set[str]]:
    """The facts of the aggressor and of a declared target of a live arc."""
    live = {"is_sandbox_mode_on()", "global.sandbox_scenario > 0", "global.sandbox_scenario_phase < 3",
            "global.sandbox_aggressor != 0"}
    # scenario_enemies[] is filled on both sides
    enemy = live | {"any_other_country:"}
    return enemy | {"tag(var:global.sandbox_aggressor)"}, set(enemy)


FOCUS_WEIGHT_MACROS = (("ai_scenario_focus_boost", ()), ("ai_scenario_focus_boost_variant", ("0",)),
                       ("ai_scenario_focus_boost_arc", ("1",)), ("ai_scenario_focus_boost_variant_arc", ("1", "0")),
                       ("ai_scenario_focus_suppress", ()), ("ai_scenario_focus_suppress_arc", ("1",)))


def live_conditions(lines: list[str]) -> set[str]:
    return {line for line in lines if line.startswith("is_live_scenario_")}


def test_target_with_an_arc_of_its_own_gets_no_scenario_weights() -> None:
    aggressor, target = live_countries()
    # a target passes the wide trigger, whatever arc it drives itself
    assert "is_live_scenario_aggressor()" in live_triggers(target)
    forms = {name: live_conditions([stmt for stmt, _ in hsl_macro(source(MACROS), name, args)])
             for name, args in FOCUS_WEIGHT_MACROS}
    mod = make_mod({"axis_expansion.toml": AFTER_SPEC}, graph=AFTER_GRAPH, include=AFTER_INCLUDE)
    assert run(mod).returncode == 0
    text = (mod / "common" / "national_focus" / "germany.include").read_text(encoding="utf-8")
    forms["after"] = live_conditions([line.strip() for line in text.splitlines()])
    for name, conditions in forms.items():
        assert conditions and conditions <= live_triggers(aggressor), (name, conditions)
        assert not conditions <= live_triggers(target), (name, conditions)


def test_rebuild_replaces_the_after_splice_of_the_old_trigger() -> None:
    mod = make_mod({"axis_expansion.toml": AFTER_SPEC}, graph=AFTER_GRAPH, include=AFTER_INCLUDE)
    assert run(mod).returncode == 0
    path = mod / "common" / "national_focus" / "germany.include"
    text = path.read_text(encoding="utf-8")
    old = text.replace("is_live_scenario_driving_aggressor()", "is_live_scenario_aggressor()")
    assert old != text
    path.write_text(old, encoding="utf-8")
    assert run(mod, "--check").returncode != 0
    assert run(mod).returncode == 0
    assert path.read_text(encoding="utf-8") == text


def test_capitulation_hook_counts_only_the_driving_aggressor() -> None:
    body = hsl_block(source(ENGINE), "sandbox_scenario_note_capitulation():")
    aggressor, target = live_countries()
    for name, country, war, recorded in (("aggressor", aggressor, set(), 1),
                                         ("target", target, set(), 0),
                                         ("bystander", set(), set(), 0),
                                         ("own civil war", aggressor, {"sandbox_in_engine_civil_war()"}, 0),
                                         ("other side", aggressor, {"FROM->sandbox_cw_other_side()"}, 0)):
        state = {"sandbox_scenario_capitulated": 0}
        run_block(body, live_triggers(country) | war, state, [])
        assert state["sandbox_scenario_capitulated"] == recorded, name


def test_war_goal_hold_block_per_aggressor() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    path = mod / "common" / "ai_strategy" / "99_sandbox_scenario_restraint_gen.hsl"
    text = path.read_text(encoding="utf-8")
    assert text.count("sandbox_war_goal_hold_GER:\n  reversed()\n") == 1, text
    block = text[text.index("sandbox_war_goal_hold_GER:"):]
    for line in ("    GER->has_wargoal_against(PREV)\n",
                 "    not has_war_with(GER)\n",
                 "    not THIS in global.sandbox_targets[]\n",
                 "    not has_country_flag(sandbox_scenario_war_allowed)\n",
                 "    id(GER)\n    value(-2000)\n",
                 "    id(GER)\n    value(-200)\n"):
        assert line in block, block
    # A file from before the rule: only the per-target blocks.
    path.write_text(text[:text.index("sandbox_war_goal_hold_GER:")], encoding="utf-8")
    r = run(mod, "--check")
    assert r.returncode != 0
    assert "no war-goal hold block for aggressor GER" in r.stdout + r.stderr


def test_no_pact_blocks_on_both_sides_of_a_live_arc() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    path = mod / "common" / "ai_strategy" / "99_sandbox_scenario_restraint_gen.hsl"
    text = path.read_text(encoding="utf-8")
    targets = re.findall(r"^sandbox_no_pact_([A-Z0-9]{3}):$", text, re.M)
    assert targets and targets == re.findall(r"^sandbox_restraint_([A-Z0-9]{3}):$", text, re.M), text
    refuse = ("  ai_strategy:\n    type(diplo_action_desire)\n    id({0})\n"
              "    target(non_aggression_pact)\n    value(-5000)\n"
              "  ai_strategy:\n    type(diplo_action_acceptance)\n    id({0})\n"
              "    target(non_aggression_pact)\n    value(-5000)\n")
    for name, other, lines in (
            (f"sandbox_no_pact_{targets[0]}", targets[0],
             ("    is_live_scenario_driving_aggressor()\n",
              f"    {targets[0]} in global.sandbox_targets[]\n",
              f"    not has_non_aggression_pact_with({targets[0]})\n")),
            ("sandbox_no_pact_with_GER", "GER",
             ("    GER->is_live_scenario_driving_aggressor()\n",
              "    THIS in global.sandbox_targets[]\n",
              "    not has_non_aggression_pact_with(GER)\n"))):
        block = text[text.index(name + ":\n"):].split("\n\n")[0] + "\n"
        assert "reversed()" not in block, block
        assert "  abort_when_not_enabled()\n" in block, block
        for line in lines:
            assert line in block, block
        assert block.endswith(refuse.format(other)), block


def test_needed_focuses_follow_the_tree() -> None:
    b = _builder()
    tree = {"root": ([], [], []),
            "oil_a": ([["root"]], ["oil_b"], []), "oil_b": ([["root"]], ["oil_a"], []),
            "narrow": ([["oil_a", "oil_b"]], [], []),
            "extra": ([["root"]], [], []),
            # any way to open `narrow` opens this group too, so `extra` is not needed
            "goal": ([["narrow"], ["extra", "oil_a", "oil_b"]], [], []),
            "wrong": ([["root"]], ["path"], []), "path": ([["root"]], ["wrong"], []),
            "behind_wrong": ([["wrong"]], [], []),
            "end": ([["goal"], ["path"], ["behind_wrong", "narrow"]], [], [])}
    assert b.needed_focuses(tree, ["path", "goal", "end"]) == {
        "root", "oil_a", "oil_b", "narrow", "path", "goal", "end"}
    # a suppressed alternative is no way through
    assert "oil_b" not in b.needed_focuses(tree, ["path", "goal", "end"], {"oil_b"})


def test_factors_drop_only_while_the_arc_is_driven() -> None:
    b = _builder()
    text = ("  focus[id = GER_x]:\n    ai_will_do:\n      modifier:\n        $crossroad_modifier(2)\n"
            "      modifier:\n        $ai_mic_modifier()\n        sandbox_sau_drives_arabian_arc(no)\n"
            "      modifier:\n        $ai_war_support_modifier()\n"
            "  focus[id = GER_y]:\n    ai_will_do:\n      modifier:\n        $ai_mic_modifier()\n"
            "        $unless_drives_arc(3)\n")
    got = b.converge_factor_conditions(text, {"GER_x": [(1, None), (2, frozenset({1}))]})
    lines = "        $unless_drives_arc(1)\n        $unless_drives_arc_variant(2, 1)\n"
    assert got.count(lines) == 2, got
    assert "$crossroad_modifier(2)\n" + lines in got, got
    assert "sandbox_sau_drives_arabian_arc" not in got and "unless_drives_arc(3)" not in got, got
    assert "$ai_war_support_modifier()\n  focus" in got, got
    assert b.converge_factor_conditions(got, {"GER_x": [(1, None), (2, frozenset({1}))]}) == got


def test_path_factor_without_the_condition_fails_check() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC},
                   include=INCLUDE.replace("        $ai_sandbox_modifier()\n",
                                           "        $ai_sandbox_modifier()\n      +modifier:\n"
                                           "        $crossroad_modifier(2)\n"))
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    path = mod / "common" / "national_focus" / "germany.include"
    text = path.read_text(encoding="utf-8")
    assert text.count("$crossroad_modifier(2)\n        $unless_drives_arc(1)\n") == 3, text
    assert run(mod, "--check").returncode == 0
    path.write_text(text.replace("        $unless_drives_arc(1)\n", "", 1), encoding="utf-8")
    r = run(mod, "--check")
    assert r.returncode != 0
    assert "crossroad or MIC factor" in r.stdout + r.stderr, r.stdout


def test_arc_is_not_drawn_under_another_tree() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    tree = mod / "common" / "national_focus" / "germany.txt"
    tree.write_text(tree.read_text(encoding="utf-8").replace(
        "focus_tree = {", "focus_tree = {\n\tid = german_focus", 1), encoding="utf-8")
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    gen = mod / "common" / "scripted_effects" / "99_sandbox_scenarios_gen.hsl"
    text = gen.read_text(encoding="utf-8")
    test = text.index("if not GER->has_focus_tree(german_focus):")
    skip = text.index("$sandbox_log_sc(sc_skip_tree, axis)", test)
    assert skip < text.index(".add(", test), text[test:test + 400]
    assert run(mod, "--check").returncode == 0


def test_tree_test_comes_before_the_skip_trigger() -> None:
    import tomllib
    b = _builder()
    data = tomllib.loads(textwrap.dedent(GOOD_SPEC).lstrip("\\\n"))
    data["skip_if"] = "sandbox_probe_skip"
    lines = b.render_gen_hsl([("axis_expansion", data)], None, {"GER": "german_focus"}).split("\n")
    at = next(i for i, line in enumerate(lines) if "has_focus_tree(german_focus)" in line)
    pad = lines[at][:len(lines[at]) - len(lines[at].lstrip())]
    assert lines[at + 2] == f"{pad}elif GER->sandbox_probe_skip():", lines[at:at + 8]
    assert "has_focus_tree" not in b.render_gen_hsl([("axis_expansion", data)])


def test_hand_kept_source_takes_the_splices() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    inc = mod / "common" / "national_focus" / "germany.include"
    hand = inc.with_name("germany.include.vanilla")
    inc.rename(hand)
    r = run(mod)
    assert r.returncode == 0, r.stdout + r.stderr
    assert hand.read_text(encoding="utf-8").count("$ai_scenario_focus_boost()") == 3
    assert not inc.exists()
    assert run(mod, "--check").returncode == 0


def test_unconditional_zero_on_a_boosted_focus_fails_check() -> None:
    mod = make_mod({"axis_expansion.toml": GOOD_SPEC})
    assert run(mod).returncode == 0
    tree = mod / "common" / "national_focus" / "germany.txt"
    plain = tree.read_text(encoding="utf-8")
    head = "id = GER_anschluss\n"
    assert head in plain
    zero = "\t\tai_will_do = {\n\t\t\tfactor = 1\n\t\t\tmodifier = { factor = 0 %s}\n\t\t}\n"
    tree.write_text(plain.replace(head, head + zero % ""), encoding="utf-8")
    r = run(mod, "--check")
    assert r.returncode == 1 and "unconditional zero" in r.stdout, r.stdout
    tree.write_text(plain.replace(head, head + zero % "is_sandbox_mode_on = no "), encoding="utf-8")
    r = run(mod, "--check")
    assert r.returncode == 0, r.stdout


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {t.__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
