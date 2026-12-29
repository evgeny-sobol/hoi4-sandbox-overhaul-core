#!/usr/bin/env python3
"""Guard: the iteration-2 invariants that compile clean when broken (issue 10).

Nineteen checks, each one asserting a decision recorded in an ADR or the spec:

1. ADR-0010: zero `*.gui` files in the mod (no `interface/` overrides, no
   `scripted_gui` panels). A `.gui` copy silently couples both mods to upstream
   container names and coordinates.
2. ADR-0007: `check_economic_posture.py` still passes, which pins the 825 generated
   `ai_strategy` plans and the per-tier economic contract.
3. ADR-0011: no per-tag `targeted_modifier` idea table in the sandbox idea files.
4. Spec section 5: every peak ultimatum in every shipped arc carries a
   `create_wargoal` on `Defy` and a real price on `Submit` (state transfer, puppet
   or `sandbox_appeasement_concessions`). A `Submit` that only costs war support is
   the defect ticket 08 fixed and the one a retyped option reintroduces.
5. `sync_core.py --check` reports no drift other than the documented `AGENTS.md`
   lore-attribution line (the tool overwrites that file with core's copy).
6. `build_scenario_catalog.py --check` agrees with the arc specs.
7. The national-focus `ai_will_do` gate covers every focus the game loads: the
   vanilla tool for `_sandbox`, and a parity scan against the Rt56 sources for
   `_sandbox-r56`, whose includes carry per-focus extras the vanilla tool cannot
   read back.
8. Every option of every crisis event (`sandbox_<arc>.1`) writes its
   `sc_crisis` line: `<arc>_crisis` for option a, `<arc>_crisis_declined` for
   the others. Without it a refusal reads like an event that never fired.
9. Ticket scenario-engine-regressions/77: no focus include aims a war goal gate
   or a diplomacy weight at its own country. `$PREV` and `$ROOT` at the level of
   a focus block are the country that takes the focus, so such a gate tests
   itself and the AI weight reads an opinion of itself.
10. Ticket scenario-engine-regressions/78: a state id in our sources names the
    land we mean in the game of that mod. It exists in `history/states`; an id
    whose state file has another name in Rt56 than in vanilla is never written in
    a file synced from core; and a `_sandbox-r56` file does not repeat such an id
    from the same block of the `_sandbox` file of the same name, which is how a
    vanilla id gets copied over.
11. Ticket scenario-engine-regressions/78: a focus include tests `targets[0]` to
    `targets[n-1]` of an owner list, where n is what the mod's
    `sandbox_state_lists.hml` and the updater put into it.
12. Ticket scenario-engine-regressions/79: `scenario_join_scorer` scores 0 for
    a faction leader and for a country at war. Each gate is a modifier of its
    own (two triggers in one modifier are an AND) and no `add` follows it,
    which would lift the score above 0 again.
13. Ticket scenario-engine-regressions/80: a focus whose reward attacks an open
    set (an ideology, a continent, all majors) has a war goal gate over that set,
    or one that names every tag of a category the reward names. A gate on a few
    fixed tags protects only them. Behind an open gate the AI weights name no
    antagonism, rivalry or fixed friend. `analyze_war_focus_targets.py` reads the
    rewards; a focus it cannot judge is listed in WAR_SET_EXEMPT with the reason.
    An offer to the own allies or subjects is no war goal: a focus that only offers is
    exempt, and the gate of one that also attacks at once looks at the attacked alone.
14. Ticket scenario-engine-regressions/82: a country is never a target of its own
    focus. No weight names the only tag of the tree (opinion, force assessment,
    rivalry, friend test), except under a war filter, which excludes the focus
    country. In shared trees the two guards in core do it: `is_friend_of_PREV`
    is false for the country itself and `force_assessment_target_into` skips it.
15. Ticket scenario-engine-regressions/83: a focus whose reward leads to no war
    has no war goal gate and no war weight (war support, antagonism, rivalry,
    betrayal). A war is what `analyze_war_focus_targets.py` reads from the reward
    and its events, plus `will_lead_to_war_with` and `add_to_war`. NO_WAR_EXEMPT
    lists, with the reason, the rewards that are hostile without a war goal and
    those whose war the reading does not see.
16. Ticket scenario-engine-regressions/81: a focus whose reward gives a war goal
    or declares war at once has a war goal gate in its `available`. At once means
    without anybody's choice: a tooltip, or an option of an event that has more
    than one, is not. NO_GATE_EXEMPT lists, with the reason, the rewards that
    attack nobody a gate would be asked about.
17. Ticket scenario-engine-regressions/85: an own subject, the overlord and a
    fellow subject close no war focus and are no betrayal. The shared war goal
    gate and the friend tests of the focus weights carry the exemption, and no
    focus include calls a friend test that lacks it.
18. Ticket scenario-engine-regressions/89: the target variant is compared with its
    number, never with a letter. A HoI4 variable reads a bare word as 0, so a
    letter holds for the first variant only. Checked in the sources, both in a
    plain comparison and in the variant argument of the boost macros.
19. Ticket civil-war-cap/20: an event never holds the AI back from a civil war by
    the cap alone, which lets it start the next one the day after the last. It
    uses `sandbox_civil_war_ai_blocked()`, cap or cooldown (`Civil Wars.md`,
    Pattern B). Only the event sources are read: the focus weights and the
    definition of the blocked test use the cap on purpose.

Usage:
    check_acceptance_static.py [mod_dir ...] [--self-test]

Without a mod_dir both default mod folders are checked. `--self-test` runs each
check against a deliberately broken fixture and requires every one to report a
problem, so the guard itself is proven to fail when fed a violation. Exit 1 on
any violation, 2 on a usage error.
"""
from __future__ import annotations

import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata

HERE = pathlib.Path(__file__).resolve().parent
MODS = [
    pathlib.Path(r"C:\Users\evgeny\Documents\Paradox Interactive\Hearts of Iron IV\mod\_sandbox"),
    pathlib.Path(r"C:\Users\evgeny\Documents\Paradox Interactive\Hearts of Iron IV\mod\_sandbox-r56"),
]
VANILLA_FOCUS = pathlib.Path(r"C:\Games\Steam\steamapps\common\Hearts of Iron IV\common\national_focus")
RT56_FOCUS = pathlib.Path(
    r"C:\Games\Steam\steamapps\workshop\content\394360\820260968\common\national_focus")

CATALOG = pathlib.Path("common/scripted_effects/99_sandbox_scenarios.hsl")
EVENTS = pathlib.Path("events")
IDEAS = pathlib.Path("common/ideas")

PEAK = re.compile(r"(?m)^sandbox_fire_(\w+)_peak\(\):")
NEXT_EFFECT = re.compile(r"(?m)^[a-z_0-9]+\(\):")
EVENT_CALL = re.compile(r"country_event:\s*\n\s*id\((sandbox_[\w.]+)\)")
# The three ways a `Submit` can cost something real; the macro names are the
# only spelling in the arc files, the raw tokens are accepted so a future arc
# that inlines the effect is not reported as free.
SUBMIT_PRICE = ("$sandbox_submit_state(", "$sandbox_submit_puppet(",
                "$sandbox_submit_concessions(", "transfer_state = {",
                "transfer_state(", "puppet = {", "puppet(",
                "sandbox_appeasement_concessions")
DEFY_PRICE = ("$create_wargoal(", "create_wargoal = {")
OPTION = re.compile(r"(?m)^  option:\n")
SELF = r"\$(?:PREV|ROOT)\b"
SELF_TARGET = re.compile(
    SELF + r"\s*->\s*(?:can_PREV_get_wargoal_on_THIS|is_friend_of_PREV)\b"
    + "|" + SELF + r"\s+in\s+rivals\[\]"
    + r"|\$(?:ai_antagonism_modifier|ai_rivalry_modifier(?:_max)?|ai_betrayal_modifier_vs"
    r"|ai_cooperation_modifier|not_rival_of_PREV|can_get_wargoal_on|opinion_factor"
    r"|rivalry_vs_into|force_assessment_target_into)\([^)]*" + SELF)


def peak_ultimatums(catalog: str) -> dict[str, list[str]]:
    """Arc -> the event ids its peak fires, in call order."""
    out: dict[str, list[str]] = {}
    starts = list(PEAK.finditer(catalog))
    for i, m in enumerate(starts):
        end = len(catalog)
        nxt = NEXT_EFFECT.search(catalog, m.end())
        if nxt:
            end = nxt.start()
        elif i + 1 < len(starts):
            end = starts[i + 1].start()
        out[m.group(1)] = EVENT_CALL.findall(catalog[m.end():end])
    return out


def option_body(block: str, name_suffix: str) -> str | None:
    """The body of the option whose name ends in `name_suffix`."""
    parts = OPTION.split(block)
    for part in parts[1:]:
        if re.search(rf"name\([\w.]*{name_suffix}\)", part):
            return part
    return None


def ultimatum_problems(mod: pathlib.Path) -> list[str]:
    out: list[str] = []
    catalog_path = mod / CATALOG
    if not catalog_path.is_file():
        return [f"{mod.name}: missing {CATALOG}"]
    peaks = peak_ultimatums(catalog_path.read_text(encoding="utf-8", errors="replace"))
    arc_files = [p for p in (mod / EVENTS).glob("99_sandbox_scenario_*.hsl")
                 if p.name != "99_sandbox_scenario_news.hsl"]
    if len(peaks) != len(arc_files):
        out.append(f"{mod.name}: {len(peaks)} peak function(s) in the catalog, "
                   f"expected {len(arc_files)} (one per arc event file)")
    for arc, ids in peaks.items():
        if not ids:
            out.append(f"{mod.name}: {arc} peak fires no ultimatum event")
            continue
        path = mod / EVENTS / f"99_sandbox_scenario_{arc}.hsl"
        if not path.is_file():
            out.append(f"{mod.name}: {arc} peak names event(s) with no arc file {path.name}")
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for eid in sorted(set(ids)):
            pos = text.find(f"id({eid})")
            if pos < 0:
                out.append(f"{path.name}: {eid} is fired by the peak but not defined")
                continue
            nxt = re.search(r"\ncountry_event:", text[pos:])
            block = text[pos:pos + nxt.start()] if nxt else text[pos:]
            submit = option_body(block, "_a")
            defy = option_body(block, "_b")
            if submit is None or defy is None:
                out.append(f"{path.name}: {eid} is not a two-option ultimatum")
                continue
            if not any(tok in submit for tok in SUBMIT_PRICE):
                out.append(f"{path.name}: {eid} Submit option transfers nothing "
                           f"(no state, puppet or appeasement spirit)")
            if not any(tok in defy for tok in DEFY_PRICE):
                out.append(f"{path.name}: {eid} Defy option grants the aggressor no wargoal")
    return out


def crisis_log_problems(mod: pathlib.Path) -> list[str]:
    out: list[str] = []
    for path in sorted((mod / EVENTS).glob("99_sandbox_scenario_*.hsl")):
        if path.name == "99_sandbox_scenario_news.hsl":
            continue
        arc = path.stem.removeprefix("99_sandbox_scenario_")
        eid = f"sandbox_{arc}.1"
        text = path.read_text(encoding="utf-8", errors="replace")
        pos = text.find(f"id({eid})")
        if pos < 0:
            out.append(f"{path.name}: no crisis event {eid}")
            continue
        nxt = re.search(r"\ncountry_event:", text[pos:])
        block = text[pos:pos + nxt.start()] if nxt else text[pos:]
        options = OPTION.split(block)[1:]
        if not options:
            out.append(f"{path.name}: {eid} has no option")
        for part in options:
            suffix = "crisis" if re.search(rf"name\([\w.]*_a\)", part) else "crisis_declined"
            line = f"$sandbox_log_sc(sc_crisis, {arc}_{suffix})"
            if not any(l.strip() == line for l in part.splitlines()):
                out.append(f"{path.name}: an option of {eid} does not write "
                           f"sc_crisis {arc}_{suffix}")
    return out


def gui_problems(mod: pathlib.Path) -> list[str]:
    files = [p for p in mod.rglob("*.gui") if "core" not in p.relative_to(mod).parts]
    return [f"{mod.name}: {p.relative_to(mod).as_posix()} is a .gui override (ADR-0010)"
            for p in sorted(files)]


def targeted_modifier_problems(mod: pathlib.Path) -> list[str]:
    out: list[str] = []
    for path in sorted((mod / IDEAS).glob("99_sandbox*")):
        if not path.is_file():
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if "targeted_modifier" in line.split("#", 1)[0]:
                out.append(f"{path.relative_to(mod).as_posix()}:{n}: per-tag "
                           f"targeted_modifier table (ADR-0011)")
    return out


def run(cmd: list[str], cwd: pathlib.Path | None = None) -> tuple[int, str]:
    proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None,
                          capture_output=True, text=True)
    return proc.returncode, proc.stdout + proc.stderr


def economic_posture_problems(mod: pathlib.Path) -> list[str]:
    code, text = run([sys.executable, str(HERE / "check_economic_posture.py"), str(mod)])
    return [] if code == 0 else [f"{mod.name}: check_economic_posture.py exit {code}\n{text.strip()}"]


def sync_problems(mod: pathlib.Path) -> list[str]:
    tool = mod / "core/tools/sync_core.py"
    if not tool.is_file():
        return [f"{mod.name}: no {tool.relative_to(mod)}"]
    code, text = run([sys.executable, str(tool), "--check"], mod)
    # The tool writes core's AGENTS.md over each mod's copy, so that one file is
    # expected to differ; every other DIFF/ONLY-CORE entry is real drift. The
    # tool also checks the sibling mod, so read per-file entries only.
    lines = [l for l in text.splitlines()
             if re.match(r"^\s+(DIFF|ONLY-CORE) ", l) and "AGENTS.md" not in l]
    if lines:
        return [f"{mod.name}: sync_core.py --check reports drift\n" + "\n".join(lines)]
    return []


def catalog_problems(mod: pathlib.Path) -> list[str]:
    tool = mod / "core/tools/build_scenario_catalog.py"
    if not tool.is_file():
        return [f"{mod.name}: no {tool.relative_to(mod)}"]
    code, text = run([sys.executable, str(tool), ".", "--check"], mod)
    return [] if code == 0 else [f"{mod.name}: build_scenario_catalog.py --check exit {code}\n{text.strip()}"]


def focus_gate_problems(mod: pathlib.Path) -> list[str]:
    """Every focus the game loads must carry the sandbox `ai_will_do` gate."""
    if "r56" in mod.name:
        return rt56_focus_coverage(mod)
    # The vanilla tool is per-mod tooling, not a core file; use the mod's own
    # copy when this guard runs from `sandbox-mod-core`.
    tool = mod / ".scratch/scripts/disable_ai_for_national_focuses.py"
    if not tool.is_file():
        tool = HERE / "disable_ai_for_national_focuses.py"
    if not tool.is_file():
        return [f"{mod.name}: disable_ai_for_national_focuses.py not found"]
    code, text = run([sys.executable, str(tool),
                      "-in", str(VANILLA_FOCUS), "-out", str(mod / "common/national_focus"),
                      "--check"])
    return [] if code == 0 else [f"{mod.name}: focus includes drift from vanilla\n{text.strip()}"]


ROW = re.compile(r"(?m)^[ \t]*(focus|shared_focus|joint_focus)\[id = ([A-Za-z0-9_\-]+)\]:")
# A vanilla focus block opens with `focus = {` and names its id a few lines in.
# The pair of patterns was checked against the brace-aware parser in
# `disable_ai_for_national_focuses.py` on every vanilla and Rt56 focus file
# (284 files, zero disagreements), so it is a safe standalone reader here: this
# script must also run from `sandbox-mod-core`, where that tool is absent.
SRC_FOCUS = re.compile(
    r"\b(focus|shared_focus|joint_focus)\s*=\s*\{\s*(?:#[^\n]*\n\s*)*id\s*=\s*([A-Za-z0-9_\-]+)")


def rt56_focus_coverage(mod: pathlib.Path) -> list[str]:
    """Rt56 includes carry extras the vanilla tool cannot read back, so coverage
    is checked directly: every focus in the Rt56 source has a row, and the row's
    body carries an `ai_will_do` gate."""
    out: list[str] = []
    inc_dir = mod / "common/national_focus"
    if not RT56_FOCUS.is_dir():
        return [f"{mod.name}: Rt56 national_focus not found: {RT56_FOCUS}"]
    for src in sorted(RT56_FOCUS.glob("*.txt")):
        rows = SRC_FOCUS.findall(src.read_text(encoding="utf-8-sig", errors="replace"))
        if not rows:
            continue
        inc = inc_dir / (src.stem + ".include")
        if not inc.is_file():
            out.append(f"{mod.name}: no include for {src.name} ({len(rows)} focus(es))")
            continue
        body = inc.read_text(encoding="utf-8", errors="replace")
        marks = list(ROW.finditer(body))
        spans = {m.group(2): (m.end(), marks[i + 1].start() if i + 1 < len(marks) else len(body))
                 for i, m in enumerate(marks)}
        for row in rows:
            span = spans.get(row[1])
            if span is None:
                out.append(f"{inc.name}: {row[1]} has no row in the include")
            elif "ai_will_do" not in body[span[0]:span[1]]:
                out.append(f"{inc.name}: {row[1]} row carries no ai_will_do gate")
    return out


def self_target_problems(mod: pathlib.Path) -> list[str]:
    out = []
    for path in sorted((mod / "common/national_focus").glob("*.include")):
        focus = None
        for no, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            head = re.match(r"\s*\w*focus\[id\s*=\s*([^\]\s]+)\]", line)
            if head:
                focus = head.group(1)
            elif not line.lstrip().startswith("#") and SELF_TARGET.search(line):
                out.append(f"{mod.name}: {path.name}:{no} {focus} targets itself: {line.strip()}")
    return out


STATE_DIRS = {"vanilla": VANILLA_FOCUS.parents[1] / "history/states",
              "rt56": RT56_FOCUS.parents[1] / "history/states"}
STATE_REFS = (
    # a macro or trigger that takes a state id, alone or after one name
    re.compile(r"(?:\$\w*state(?!craft)\w*|\b(?:owns_state|controls_state|state|transfer_state"
               r"|has_full_control_of_state|add_state_claim|remove_state_claim|add_state_core"
               r"|remove_state_core|capital))\s*(?:\(|=)\s*(?:[A-Za-z_]\w*\s*,\s*)?(\d+)\b"),
    re.compile(r"(?<![\w.^@$?:\[])(\d+)\s*->"),
)
STATE_SCOPE = re.compile(r"^(\s*)(\d+)\s*(?::|=\s*\{)\s*$")
# (file, top-level block, state id) `_sandbox-r56` shares with `_sandbox` on
# purpose. The Rt56 reward of the two CHI sea focuses names 1017 itself
# (Beersheba there), so the war goal goes to its owner and the gate follows.
COPIED_STATE_OK = {
    ("common/sandbox_state_lists.hml", f"macro sandbox_states_{name}():", 1017)
    for name in ("CHI_sea_guidance_and_support", "CHI_sea_overlordship_over_indochina")
}
# The Rt56 reward of ENG_enforce_decolonization names 334 itself and the gate
# mirrors it: the same Borneo state under another file name.
COPIED_STATE_OK.add(("common/scripted_triggers/99_sandbox_war_targets.hsl",
                     "sandbox_war_target_ENG_enforce_decolonization:", 334))
LIST_MACRO = re.compile(r"(?m)^macro sandbox_states_(\w+)\(\):\n((?:  .*\n?)+)")


def state_names(game: str) -> dict[int, str]:
    """State id -> state file name, folded so that spelling marks do not count."""
    out = {}
    for path in STATE_DIRS[game].glob("*.txt"):
        found = re.search(r"\bid\s*=\s*(\d+)",
                          re.sub(r"#.*", "", path.read_text(encoding="utf-8-sig", errors="replace")))
        if found:
            name = unicodedata.normalize("NFKD", re.sub(r"^\d+\s*-\s*", "", path.stem)).lower()
            out[int(found.group(1))] = re.sub(r"[^a-z0-9]", "", name)
    return out


def state_refs(path: pathlib.Path) -> list[tuple[int, str, int]]:
    """(line number, top-level block, state id) of every state a file names."""
    out, parents = [], []
    for no, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        code = line.split("#")[0].rstrip()
        if not code:
            continue
        indent = len(code) - len(code.lstrip())
        parents = [(i, text) for i, text in parents if i < indent]
        scope = STATE_SCOPE.match(code)
        block = parents[0][1] if parents else code
        # a number heading a block is a state, except a weight of random_list
        if scope and not (parents and "random_list" in parents[-1][1]):
            out.append((no, block, int(scope.group(2))))
        out += [(no, block, int(n)) for pattern in STATE_REFS for n in pattern.findall(code)]
        parents.append((indent, code))
    return out


def sources(mod: pathlib.Path) -> list[pathlib.Path]:
    return [p for sub in ("common", "events") for p in sorted((mod / sub).rglob("*"))
            if p.suffix in (".hsl", ".hml", ".include")]


def state_id_problems(mod: pathlib.Path) -> list[str]:
    if not all(d.is_dir() for d in STATE_DIRS.values()):
        return [f"{mod.name}: history/states of a game not found"]
    vanilla, rt56 = state_names("vanilla"), state_names("rt56")
    here = rt56 if "r56" in mod.name else vanilla
    other_land = {i for i in here if vanilla.get(i) != rt56.get(i)}
    out = []
    for path in sources(mod):
        rel = path.relative_to(mod).as_posix()
        refs = state_refs(path)
        shared = path.suffix != ".include" and (mod / "core" / rel).is_file()
        sibling = mod.parent / "_sandbox" / rel
        copied = ({(block, i) for _, block, i in state_refs(sibling)}
                  if "r56" in mod.name and not shared and sibling.is_file() else set())
        for no, block, i in refs:
            at = f"{mod.name}: {rel}:{no} state {i}"
            if i not in here:
                out.append(f"{at} does not exist in this game")
            elif i in other_land and shared:
                out.append(f"{at} is other land in the other game ({vanilla.get(i)} / "
                           f"{rt56.get(i)}) and the file is synced from core")
            elif (i in other_land and (block, i) in copied
                  and (rel, block, i) not in COPIED_STATE_OK):
                out.append(f"{at} is a vanilla id copied from _sandbox: '{vanilla.get(i)}' "
                           f"there, '{rt56.get(i)}' in Rt56")
    return out


def list_index_problems(mod: pathlib.Path) -> list[str]:
    lists = mod / "common/sandbox_state_lists.hml"
    if not lists.is_file():
        return []
    size = {name: body.count("$add_state_owner_to_targets(")
            for name, body in LIST_MACRO.findall(lists.read_text(encoding="utf-8"))}
    # entries the updater adds itself, besides the states
    for path in (mod / "common/scripted_effects").glob("99_sandbox_???_scripted_effects.hsl"):
        for name in re.findall(r"(\w+)_targets\[\]\.add\(", path.read_text(encoding="utf-8")):
            if name in size:
                size[name] += 1
    out, gated = [], set()
    for path in sorted((mod / "common/national_focus").glob("*.include")):
        tests: dict[tuple[str, str], list[int]] = {}
        focus = ""
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            head = re.match(r"\s*\w*focus\[id\s*=\s*([^\]\s]+)\]", line)
            if head:
                focus = head.group(1)
            for name, index in re.findall(r"var:(\w+)_targets\[(\d+)\]", line.split("#")[0]):
                tests.setdefault((focus, name), []).append(int(index))
        for (focus, name), found in tests.items():
            gated.add(name)
            if sorted(found) != list(range(size.get(name, 0))):
                out.append(f"{mod.name}: {path.name} {focus} tests {len(found)} entries of "
                           f"{name}_targets, the list holds {size.get(name, 0)}")
    out += [f"{mod.name}: no include tests {name}_targets" for name in size if name not in gated]
    return out


SCORER = "common/scorers/country/99_sandbox_scorer.hsl"
JOIN_GATES = ("is_faction_leader(yes)", "has_war(yes)")


def join_gate_problems(mod: pathlib.Path) -> list[str]:
    path = mod / SCORER
    if not path.is_file():
        return [f"{mod.name}: no {SCORER}"]
    live = "\n".join(line.split("#")[0].rstrip()
                     for line in path.read_text(encoding="utf-8").splitlines())
    scorer = re.search(r"(?ms)^scenario_join_scorer:\n(.*?)(?=^\S|\Z)", live)
    if not scorer:
        return [f"{mod.name}: no scenario_join_scorer"]
    modifiers = [[line.strip() for line in part.splitlines() if line.strip()]
                 for part in re.split(r"(?m)^\s*modifier:$", scorer.group(1))[1:]]
    last_add = max((i for i, body in enumerate(modifiers)
                    if any(line.startswith("add(") for line in body)), default=-1)
    return [f"{mod.name}: scenario_join_scorer does not end at 0 on {gate}"
            for gate in JOIN_GATES
            if ["factor(0)", gate] not in modifiers[last_add + 1:]]


WAR_SET_EXEMPT = {
    "RAJ_consult_with_congress_leaders": "joins the war ENG already fights, picks no target",
    "RAJ_linlithgows_declaration_of_war": "joins the war ENG already fights, picks no target",
    "GER_african_allies": "the only war line of the shared event is for FIN, never a target here",
    "FIN_control_the_flux_of_iron_ore": "the gate names every state the demand goes to",
    "FIN_integrate_kola_and_karelia": "the gate names every state the demand goes to",
    **dict.fromkeys(("BUL_the_unification_of_the_balkans", "YUG_form_the_balkan_federation",
                     "CHI_seize_the_mantle_of_national_governance",
                     "CHL_propose_closer_cooperation"),
                    "offers only to the own allies or subjects, war follows a refusal"),
}
FIXED_WEIGHT = re.compile(r"antagonism|rivalry|\$opinion_factor|\$ai_betrayal_modifier_vs"
                          r"|\$force_assessment|->is_friend_of_PREV")


def war_set_problems(mod: pathlib.Path, roots: list[pathlib.Path] | None = None) -> list[str]:
    sys.path.insert(0, str(HERE))
    import analyze_war_focus_targets as targets

    found = {f.fid: f for f in targets.open_sets(targets.Game(mod, roots))}
    if not found:
        return [f"{mod.name}: no focus with an open war set was read"]
    problems = [f"{mod.name}: {f.file} {fid} attacks an open set and has {f.state()}"
                for fid, f in found.items()
                if f.state() not in ("open gate", "tags cover")
                and fid not in WAR_SET_EXEMPT]
    for path in sorted((mod / "common/national_focus").glob("*.include")):
        fid = None
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            head = re.match(r"\s*[+\-]?\w*focus\[id\s*=\s*([^\]\s]+)\]", line)
            if head:
                fid = head.group(1)
            elif (fid in found and found[fid].state() == "open gate"
                  and FIXED_WEIGHT.search(line.split("#")[0])):
                problems.append(f"{mod.name}: {path.stem} {fid} weighs fixed tags: {line.strip()}")
    return problems


OWN_WEIGHTS = (r"(?:opinion_factor|force_assessment_target_into|rivalry_vs_into"
               r"|ai_rivalry_modifier(?:_max)?|ai_betrayal_modifier_vs|ai_antagonism_modifier"
               r"|ai_cooperation_modifier|limited_antagonism_into|antagonism_into_other)")


def own_weight_lines(text: str, owners: dict[str, set]) -> list[tuple[str, str]]:
    """(focus, line) for every weight line that names the only owner of its tree."""
    found, fid, guard = [], None, None
    lines = [line.split("#")[0].rstrip() for line in text.splitlines()]
    lines = [line for line in lines if line.strip()]
    for i, line in enumerate(lines):
        code, indent = line.strip(), len(line) - len(line.lstrip())
        head = re.match(r"[+\-]?\w*focus\[id\s*=\s*([^\]\s]+)\]", code)
        if head:
            fid, guard = head.group(1), None
        if guard is not None and indent <= guard:
            guard = None
        if re.match(r"if .*->sandbox_war_filter_", code):
            guard = indent
        tags = owners.get(fid, set())
        if guard is not None or len(tags) != 1:
            continue
        own = next(iter(tags))
        friend = re.search(rf"(?<![\w.])\$?{own}->is_friend_of_PREV", code)
        if friend and i + 1 < len(lines) and f"{own}->sandbox_war_filter_" in lines[i + 1]:
            continue
        if friend or re.search(OWN_WEIGHTS + rf"\([^)]*\${own}\b", code):
            found.append((fid, code))
    return found


def own_target_problems(mod: pathlib.Path, roots: list[pathlib.Path] | None = None) -> list[str]:
    sys.path.insert(0, str(HERE))
    import analyze_war_focus_targets as targets

    owners = targets.Game(mod, roots).owners
    if not owners:
        return [f"{mod.name}: no focus tree was read"]
    problems = [f"{mod.name}: {path.stem} {fid} weighs its own country: {line}"
                for path in sorted((mod / "common/national_focus").glob("*.include"))
                for fid, line in own_weight_lines(path.read_text(encoding="utf-8-sig"), owners)]
    for rel, head, guard in (
            ("common/macros.hml", "macro force_assessment_target_into(_tag_):", "not tag(_tag_)"),
            ("common/scripted_triggers/99_sandbox_scripted_triggers.hsl", "is_friend_of_PREV:",
             "$is_foreign_friend_of(PREV)"),
            ("common/macros.hml", "macro is_foreign_friend_of(_country_):", "not tag(_country_)")):
        path = mod / rel
        body = path.read_text(encoding="utf-8-sig") if path.exists() else ""
        block = re.search(rf"(?ms)^{re.escape(head)}\n(.*?)(?=^\S|\Z)", body)
        if not block or guard not in block.group(1):
            problems.append(f"{mod.name}: {rel} {head} does not skip the country itself")
    return problems


WAR_GATE = re.compile(r"get_wargoal_on|sandbox_war_gate_")
WAR_WEIGHT = re.compile(r"\$ai_war_support_modifier|antagonism|rivalry|\$ai_betrayal_modifier")
NO_WAR_EXEMPT = {
    # hostile without a war goal (ticket 83, group 3: not covered by the decision)
    "ARG_anti_american_propaganda": "USA: propaganda",
    "ARG_encourage_the_red_scare": "SOV: red scare",
    "AST_reclaim_the_lost_territory": "NZL: demands to annex it",
    "AST_the_swpa_menace": "JAP: boycott",
    "AST_under_the_rule_of_canberra": "MAL, BRM: annexes them",
    "AUS_invite_spanish_exiles": "SPA: takes in its exiles, opinion penalty",
    "AUS_repeal_the_may_constitution": "GER: turns away from it, opinion penalty",
    "CONGO_colonial_ambitions": "BEL: claims and war goals for Belgium",
    "ENG_benelux_intervention": "BEL, HOL: intervention, opinion penalty",
    "ENG_embargo_germany": "GER: embargo",
    "ENG_embargo_ussr": "SOV: embargo",
    "ENG_the_british_communist_alternative": "SOV: turns the AI against it",
    "EST_form_scandinavia": "NOR, SWE, DEN, FIN: annexes them",
    "GRE_making_use_of_our_islands": "CYP: annexes it or takes a core there",
    "GXC_rumors_of_deposition": "CHI: rumours against its leader",
    "HOL_continue_the_war_in_batavia": "INS: annexes our own subject",
    "HOL_continue_the_war_in_batavia_taog": "INS: annexes our own subject",
    "ITA_balkan_ambition": "YUG, CRO, MNT: claims and ultimatum decisions",
    "ITA_demand_balearic_islands_bba": "SPA: demands the islands",
    "ITA_the_eastern_threat": "SOV: claims on its states",
    "LIT_restore_order": "POL: takes states",
    "MAN_tsr_vassalize_mengukuo": "MEN: annexes our fellow subject",
    "MAN_vassalize_mengukuo": "MEN: annexes our fellow subject",
    "POR_refuse_the_naval_blockade": "ENG: refuses its blockade",
    "RAJ_swaraj": "ENG: independence movement, opinion penalty",
    "ROM_balkans_dominance": "BUL, HUN: ends the Balkan Pact ties",
    "SIC_push_back_the_tibetans": "TIB: unlocks a border war",
    "SOV_claims_in_baltic": "EST, LAT, LIT: claims and ultimatum decisions",
    "SOV_prepare_a_war_with_japan": "JAP: unlocks a decision against its resource rights",
    "SOV_the_threat_from_the_land_of_the_rising_sun": "JAP: supports China against it",
    "SWE_strike_the_capitalist_beast_down": "GER, SOV: condemns both",
    "USA_defense_of_the_pacific": "JAP: fortifies against it",
    "uk_sanction_italy_focus": "ITA: embargo",
    "uk_sanction_japan_focus": "JAP: embargo",
    # the reward brings a war the reading does not see (group 2)
    "BEL_join_axis": "joining GER's faction brings us into its war",
    "SIA_the_phayap_army": "we join JAP's war against CHI",
}


def no_war_problems(mod: pathlib.Path, roots: list[pathlib.Path] | None = None) -> list[str]:
    sys.path.insert(0, str(HERE))
    import analyze_war_focus_targets as targets

    game = targets.Game(mod, roots)
    if not game.focuses:
        return [f"{mod.name}: no focus tree was read"]
    found: dict[str, str] = {}  # focus id -> first war gate or weight line
    for path in sorted((mod / "common/national_focus").glob("*.include")):
        fid = None
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            head = re.match(r"\s*[+\-]?\w*focus\[id\s*=\s*([^\]\s]+)\]", line)
            code = line.split("#")[0].strip()
            if head:
                fid = head.group(1)
            elif fid in game.focuses and (WAR_GATE.search(code) or WAR_WEIGHT.search(code)):
                found.setdefault(fid, f"{path.stem} {fid} has no war in its reward: {code}")
    problems = []
    for fid, message in found.items():
        if fid in NO_WAR_EXEMPT:
            continue
        scan = targets.war_victims(game, fid)[0]
        if not (scan.wars or any(o[0] == "add_to_war" for o in scan.other)
                or any(k == "will_lead_to_war_with" for k, _ in game.focuses[fid])):
            problems.append(f"{mod.name}: {message}")
    return problems


GATE_TRIGGERS = ("can_PREV_get_wargoal_on_THIS", "sandbox_can_ROOT_get_wargoal_on_THIS")
NO_GATE_EXEMPT = {
    "CZE_exclude_the_slovaks": "war on our own breakaway, Slovakia",
    "YUG_join_allies": "war on our own breakaway, Croatia",
    "VEN_rebellion": "our own civil war",
    "RAJ_give_me_blood_and_i_will_grant_you_freedom": "war of independence on our overlord's side",
    "CHI_collapse_the_coalition": "war on our own overlord",
    "AFG_unification_or_death": "never available",
}


def has_war_gate(game, tree: list, seen: frozenset = frozenset()) -> bool:
    """Does a trigger tree, scripted triggers included, ask for the Honor band?"""
    for key, val in tree:
        if key in GATE_TRIGGERS:
            return True
        if isinstance(val, list):
            if has_war_gate(game, val, seen):
                return True
        elif val == "yes" and key in game.triggers and key not in seen:
            if has_war_gate(game, game.triggers[key], seen | {key}):
                return True
    return False


def ungated_war_problems(mod: pathlib.Path, roots: list[pathlib.Path] | None = None) -> list[str]:
    sys.path.insert(0, str(HERE))
    import analyze_war_focus_targets as targets

    game = targets.Game(mod, roots)
    if not game.focuses:
        return [f"{mod.name}: no focus tree was read"]
    problems = []
    for fid in sorted(game.focuses):
        if fid in NO_GATE_EXEMPT:
            continue
        victims = targets.war_victims(game, fid, at_once=True)[1]
        if victims and not any(has_war_gate(game, val) for key, val in game.focuses[fid]
                               if key == "available" and isinstance(val, list)):
            problems.append(f"{mod.name}: {game.files[fid]} {fid} goes to war at once on "
                            f"{', '.join(victims[:4])} and has no war goal gate")
    return problems


TRIGGERS = "common/scripted_triggers/99_sandbox_scripted_triggers.hsl"
# What carries the exemption of the own hierarchy: (file, block header, text the
# block must hold).
HIERARCHY_RULE = (
    ("common/macros.hml", "macro wargoal_allowed_for(_attacker_):",
     "not sandbox_is_hierarchy_of_{_attacker_}()"),
    ("common/macros.hml", "macro is_foreign_friend_of(_country_):",
     "not sandbox_is_hierarchy_of_{_country_}()"),
    (TRIGGERS, "is_friend_of_PREV:", "$is_foreign_friend_of(PREV)"),
    (TRIGGERS, "is_betrayal_target_of_ROOT:", "not sandbox_is_hierarchy_of_ROOT()"),
    (TRIGGERS, "is_foreign_friend_of_ROOT:", "not sandbox_is_hierarchy_of_ROOT()"),
    (TRIGGERS, "sandbox_is_hierarchy_of_PREV:", "is_subject_of(PREV)"),
    (TRIGGERS, "sandbox_is_hierarchy_of_PREV:", "PREV->is_subject_of(PREV)"),
    (TRIGGERS, "sandbox_is_hierarchy_of_PREV:", "sandbox_is_fellow_subject_of_PREV()"),
    (TRIGGERS, "sandbox_is_hierarchy_of_ROOT:", "is_subject_of(ROOT)"),
    (TRIGGERS, "sandbox_is_hierarchy_of_ROOT:", "ROOT->is_subject_of(PREV)"),
    (TRIGGERS, "sandbox_is_hierarchy_of_ROOT:", "sandbox_is_fellow_subject_of_ROOT()"),
)
# Friend tests without the exemption: in a focus they count the own subject or
# overlord as a friend.
STRICT_FRIEND = re.compile(r"\b(?:is_friend_of_(?:ROOT|FROM)|sandbox_is_any_friend_of_PREV|"
                           r"sandbox_can_PREV_press_casus_on_THIS)\b|\$is_(?:other_)?friend_of\(")


def hierarchy_problems(mod: pathlib.Path) -> list[str]:
    def live(path: pathlib.Path) -> str:
        return "\n".join(line.split("#")[0].rstrip()
                         for line in path.read_text(encoding="utf-8-sig").splitlines())

    out = []
    for rel, header, needed in HIERARCHY_RULE:
        path = mod / rel
        block = path.is_file() and re.search(
            rf"(?ms)^{re.escape(header)}\n(.*?)(?=^\S|\Z)", live(path))
        if not block or not re.search(rf"(?<![\w>]){re.escape(needed)}", block.group(1)):
            out.append(f"{mod.name}: {rel} '{header}' lacks '{needed}'")
    for path in sorted((mod / "common/national_focus").glob("*.include")):
        for no, line in enumerate(live(path).splitlines(), 1):
            found = STRICT_FRIEND.search(line)
            if found:
                out.append(f"{mod.name}: {path.name}:{no} {found.group(0)} counts the own "
                           "subject or overlord as a friend")
    return out


VARIANT_LETTER = re.compile(
    r"(?:sandbox_target_variant\s*(?:==|!=|<=|>=|<|>|=)\s*"
    r"|\$ai_scenario_focus_boost_variant\(\s*"
    r"|\$ai_scenario_focus_boost_variant_arc\(\s*\d+\s*,\s*)"
    r"([A-Za-z]\w*)")


def variant_letter_problems(mod: pathlib.Path) -> list[str]:
    out: list[str] = []
    for path in sorted(p for ext in ("*.hsl", "*.include", "*.hml") for p in mod.rglob(ext)):
        rel = path.relative_to(mod)
        if rel.parts[0] in ("core", ".scratch"):
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            found = VARIANT_LETTER.search(line.split("#", 1)[0])
            if found:
                out.append(f"{mod.name}: {rel.as_posix()}:{n}: the target variant is compared "
                           f"with {found[1]!r}; use its number")
    return out


def cap_alone_problems(mod: pathlib.Path) -> list[str]:
    out: list[str] = []
    for path in sorted(p for ext in ("*.hsl", "*.include") for p in (mod / EVENTS).rglob(ext)):
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if "sandbox_civil_war_cap_reached" in line.split("#", 1)[0]:
                out.append(f"{mod.name}: {path.relative_to(mod).as_posix()}:{n}: an event tests "
                           f"the civil-war cap alone; use sandbox_civil_war_ai_blocked()")
    return out


CHECKS = (
    ("gui", gui_problems),
    ("targeted_modifier", targeted_modifier_problems),
    ("ultimatum", ultimatum_problems),
    ("crisis_log", crisis_log_problems),
    ("economic_posture", economic_posture_problems),
    ("sync", sync_problems),
    ("catalog", catalog_problems),
    ("focus_gate", focus_gate_problems),
    ("self_target", self_target_problems),
    ("state_id", state_id_problems),
    ("list_index", list_index_problems),
    ("join_gate", join_gate_problems),
    ("war_set", war_set_problems),
    ("own_target", own_target_problems),
    ("no_war", no_war_problems),
    ("ungated_war", ungated_war_problems),
    ("hierarchy", hierarchy_problems),
    ("variant_letter", variant_letter_problems),
    ("cap_alone", cap_alone_problems),
)
CHECKS_BY_NAME = dict(CHECKS)


# ---------------------------------------------------------------------------
# negative self-test: every check must fail on a fixture that violates it
# ---------------------------------------------------------------------------

ARCS = ("nazi_germany", "fascist_italy", "militarist_japan",
        "soviet_west", "napoleonic_france", "monarchical_great_britain")


def scorer_fixture(*modifiers: str) -> str:
    return "scenario_join_scorer:\n  targets:\n    score:\n" + "".join(
        "      modifier:\n" + "".join(f"        {line}\n" for line in body.split("; "))
        for body in modifiers)


CLEAN_SCORER = scorer_fixture("add(5); x()", "factor(0); is_faction_leader(yes)",
                              "factor(0); has_war(yes)")


def fixture(root: pathlib.Path, name: str) -> pathlib.Path:
    mod = root / name
    (mod / "common/scripted_effects").mkdir(parents=True, exist_ok=True)
    (mod / "common/ideas").mkdir(parents=True, exist_ok=True)
    (mod / "events").mkdir(parents=True, exist_ok=True)
    (mod / SCORER).parent.mkdir(parents=True, exist_ok=True)
    (mod / SCORER).write_text(CLEAN_SCORER, encoding="utf-8")
    (mod / CATALOG).write_text("\n".join(
        f"sandbox_fire_{a}_peak():\n  if x:\n    T:\n      country_event:\n        id(sandbox_{a}.2)\n"
        for a in ARCS), encoding="utf-8")
    for arc in ARCS:
        (mod / EVENTS / f"99_sandbox_scenario_{arc}.hsl").write_text(
            f"country_event:\n  id(sandbox_{arc}.1)\n  option:\n"
            f"    name(sandbox_{arc}_1_a)\n    $sandbox_log_sc(sc_crisis, {arc}_crisis)\n"
            f"  option:\n    name(sandbox_{arc}_1_b)\n"
            f"    $sandbox_log_sc(sc_crisis, {arc}_crisis_declined)\n"
            f"country_event:\n  id(sandbox_{arc}.2)\n  option:\n"
            f"    name(sandbox_{arc}_2_a)\n    $sandbox_submit_state(T, 1)\n"
            f"  option:\n    name(sandbox_{arc}_2_b)\n    $create_wargoal(PREV, topple_government)\n",
            encoding="utf-8")
    for rel in sorted({rule[0] for rule in HIERARCHY_RULE}):
        blocks: dict[str, str] = {}
        for _, header, needed in (rule for rule in HIERARCHY_RULE if rule[0] == rel):
            blocks[header] = blocks.get(header, "") + f"  {needed}\n"
        (mod / rel).parent.mkdir(parents=True, exist_ok=True)
        (mod / rel).write_text("".join(f"{h}\n{body}\n" for h, body in blocks.items()),
                               encoding="utf-8")
    return mod


def negative_self_test() -> int:
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        mod = fixture(root / "mods", "_sandbox")

        def broken(check, label, mutate) -> None:
            nonlocal failures
            work = root / label
            shutil.copytree(mod, work)
            mutate(work)
            if not CHECKS_BY_NAME[check](work):
                print(f"SELFTEST FAIL {check}: {label} was not caught")
                failures += 1

        for check, fn in CHECKS:
            if check in ("economic_posture", "sync", "catalog", "focus_gate", "war_set", "own_target",
                         "no_war", "ungated_war"):
                continue  # subprocess/vanilla checks: proven below
            if fn(mod):
                print(f"SELFTEST FAIL {check}: flagged the clean fixture")
                failures += 1

        def add_gui(m: pathlib.Path) -> None:
            (m / "interface").mkdir(exist_ok=True)
            (m / "interface/panel.gui").write_text("guiTypes = {}\n", encoding="utf-8")

        def add_targeted(m: pathlib.Path) -> None:
            (m / "common/ideas/99_sandbox_ideas.txt").write_text(
                "\t\ttargeted_modifier = { tag = POL attack_bonus_against = 0.1 }\n",
                encoding="utf-8")

        def strip(token: str, repl: str):
            def mutate(m: pathlib.Path) -> None:
                p = m / EVENTS / "99_sandbox_scenario_nazi_germany.hsl"
                p.write_text(p.read_text(encoding="utf-8").replace(token, repl), encoding="utf-8")
            return mutate

        def add_self_target(line: str):
            def mutate(m: pathlib.Path) -> None:
                (m / "common/national_focus").mkdir(parents=True, exist_ok=True)
                (m / "common/national_focus/x.include").write_text(
                    f"  focus[id = X_y-z]:\n    available:\n      {line}\n", encoding="utf-8")
            return mutate

        broken("self_target", "self_gate", add_self_target("$PREV->can_PREV_get_wargoal_on_THIS()"))
        broken("self_target", "self_weight", add_self_target("$ai_antagonism_modifier($ROOT)"))
        broken("self_target", "self_mixed", add_self_target("$ai_rivalry_modifier_max($TUR, $PREV)"))
        broken("self_target", "self_rival", add_self_target("$ROOT in rivals[]"))

        def scorer(*modifiers: str):
            def mutate(m: pathlib.Path) -> None:
                (m / SCORER).write_text(scorer_fixture(*modifiers), encoding="utf-8")
            return mutate

        leader, war = "factor(0); is_faction_leader(yes)", "factor(0); has_war(yes)"
        broken("join_gate", "join_no_leader", scorer("add(5); x()", war))
        broken("join_gate", "join_no_war", scorer("add(5); x()", leader))
        broken("join_gate", "join_old", scorer("add(5); x()", "factor(0); has_war_with(FROM)"))
        broken("join_gate", "join_and", scorer("factor(0); is_faction_leader(yes); has_war(yes)"))
        broken("join_gate", "join_add_after", scorer(leader, war, "add(5); x()"))
        broken("join_gate", "join_commented",
               scorer(war, "factor(0); # is_faction_leader(yes)"))

        def edit(rel: str, old: str, new: str):
            def mutate(m: pathlib.Path) -> None:
                p = m / rel
                text = p.read_text(encoding="utf-8")
                assert old in text, (rel, old)
                p.write_text(text.replace(old, new), encoding="utf-8")
            return mutate

        broken("hierarchy", "hierarchy_gate",
               edit("common/macros.hml", "not sandbox_is_hierarchy_of_{_attacker_}()", ""))
        broken("hierarchy", "hierarchy_betrayal",
               edit(TRIGGERS, "not sandbox_is_hierarchy_of_ROOT()", ""))
        broken("hierarchy", "hierarchy_fellow",
               edit(TRIGGERS, "sandbox_is_fellow_subject_of_PREV()", ""))
        broken("hierarchy", "hierarchy_strict_focus", add_self_target("is_friend_of_ROOT()"))

        def add_variant_line(line: str):
            def mutate(m: pathlib.Path) -> None:
                (m / "common/national_focus").mkdir(parents=True, exist_ok=True)
                (m / "common/national_focus/v.include").write_text(f"        {line}\n", encoding="utf-8")
            return mutate

        broken("variant_letter", "variant_compare",
               add_variant_line("global.sandbox_target_variant == b"))
        broken("variant_letter", "variant_boost",
               add_variant_line("$ai_scenario_focus_boost_variant(a)"))
        broken("variant_letter", "variant_boost_arc",
               add_variant_line("$ai_scenario_focus_boost_variant_arc(4, b)"))

        def add_event_line(line: str):
            def mutate(m: pathlib.Path) -> None:
                (m / EVENTS / "c.include").write_text(f"        {line}\n", encoding="utf-8")
            return mutate

        broken("cap_alone", "cap_option", add_event_line("sandbox_civil_war_cap_reached()"))
        broken("cap_alone", "cap_trigger", add_event_line("not sandbox_civil_war_cap_reached()"))

        broken("gui", "gui", add_gui)
        broken("targeted_modifier", "targeted_modifier", add_targeted)
        broken("ultimatum", "ultimatum_defy", strip("$create_wargoal(PREV, topple_government)", ""))
        broken("crisis_log", "crisis_declined",
               strip("$sandbox_log_sc(sc_crisis, nazi_germany_crisis_declined)", ""))
        broken("crisis_log", "crisis_taken",
               strip("$sandbox_log_sc(sc_crisis, nazi_germany_crisis)", ""))
        broken("ultimatum", "ultimatum_submit", strip("$sandbox_submit_state(T, 1)", "add_war_support(0.1)"))

        def tree(label: str, files: dict[str, str]) -> pathlib.Path:
            base = root / "states" / label
            for rel, text in files.items():
                target = base / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            return base / "_sandbox-r56"

        def caught(check: str, label: str, files: dict[str, str], expected: bool = True) -> None:
            nonlocal failures
            if bool(CHECKS_BY_NAME[check](tree(label, files))) != expected:
                print(f"SELFTEST FAIL {check}: {label}")
                failures += 1

        # 972 is South Sudetenland in vanilla and the Virgin Islands in Rt56
        use = "x():\n  $add_state_owner_to_targets(L, 972)\n"
        caught("state_id", "shared", {"_sandbox-r56/common/x.hsl": use,
                                      "_sandbox-r56/core/common/x.hsl": use})
        caught("state_id", "copied", {"_sandbox-r56/events/x.hsl": use, "_sandbox/events/x.hsl": use})
        caught("state_id", "own", {"_sandbox-r56/events/x.hsl": use}, expected=False)
        caught("state_id", "missing", {"_sandbox-r56/events/x.hsl": "x():\n  99999->owner->y()\n"})
        caught("state_id", "weight", {"_sandbox-r56/events/x.hsl":
                                      "x():\n  random_list:\n    99999:\n      y()\n"}, expected=False)
        lists = ("macro sandbox_states_L():\n"
                 "  $add_state_owner_to_targets(L_targets, 1)\n"
                 "  $add_state_owner_to_targets(L_targets, 2)\n")
        gate = "  focus[id = X]:\n    available:\n" + "".join(
            f"      var:L_targets[{k}]->y()\n" for k in range(2))
        caught("list_index", "fit", {"_sandbox-r56/common/sandbox_state_lists.hml": lists,
                                     "_sandbox-r56/common/national_focus/x.include": gate},
               expected=False)
        caught("list_index", "short", {"_sandbox-r56/common/sandbox_state_lists.hml": lists,
                                       "_sandbox-r56/common/national_focus/x.include":
                                       gate.replace("      var:L_targets[1]->y()\n", "")})
        caught("list_index", "ungated", {"_sandbox-r56/common/sandbox_state_lists.hml": lists})

        def war_set(label: str, gate: str, weight: str, expected: bool) -> None:
            nonlocal failures
            base = root / "war_set" / label / "_sandbox"
            (base / "common/national_focus").mkdir(parents=True)
            (base / "common/national_focus/x.txt").write_text(
                "focus_tree = { country = { modifier = { tag = TAG } } focus = { id = X "
                "available = { " + gate + " } completion_reward = { every_other_country = { "
                "limit = { has_government = communism } ROOT = { create_wargoal = { "
                "target = PREV type = annex_everything } } } } } }\n", encoding="utf-8")
            (base / "common/national_focus/x.include").write_text(
                f"  focus[id = X]:\n    ai_will_do:\n      +modifier:\n        {weight}\n",
                encoding="utf-8")
            if bool(war_set_problems(base, [base])) != expected:
                print(f"SELFTEST FAIL war_set: {label}")
                failures += 1

        open_gate = "all_other_country = { can_PREV_get_wargoal_on_THIS = yes }"
        war_set("open", open_gate, "$ai_betrayal_modifier()", expected=False)
        war_set("no_gate", "is_subject = no", "$ai_betrayal_modifier()", expected=True)
        war_set("fixed", "SOV = { can_PREV_get_wargoal_on_THIS = yes }",
                "$ai_betrayal_modifier()", expected=True)
        war_set("antagonism", open_gate, "$ai_antagonism_modifier($SOV)", expected=True)
        war_set("fixed_friend", open_gate, "$SOV->is_friend_of_PREV()", expected=True)

        guards = {
            "common/macros.hml":
                "macro force_assessment_target_into(_tag_):\n"
                "  if country_exists(_tag_) and not tag(_tag_):\n    y()\n"
                "macro is_foreign_friend_of(_country_):\n  not tag(_country_)\n",
            "common/scripted_triggers/99_sandbox_scripted_triggers.hsl":
                "is_friend_of_PREV:\n  $is_foreign_friend_of(PREV)\n",
        }

        def own_target(label: str, weight: str, expected: bool, broken_guard: str = "") -> None:
            nonlocal failures
            base = root / "own_target" / label / "_sandbox"
            files = {
                "common/national_focus/x.txt":
                    "focus_tree = { country = { modifier = { tag = TAG } } focus = { id = X } }\n",
                "common/national_focus/x.include":
                    f"  focus[id = X]:\n    ai_will_do:\n      +modifier:\n        {weight}\n",
                **{rel: text.replace(broken_guard, "") if broken_guard else text
                   for rel, text in guards.items()},
            }
            for rel, text in files.items():
                target = base / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            if bool(own_target_problems(base, [base])) != expected:
                print(f"SELFTEST FAIL own_target: {label}")
                failures += 1

        own_target("other", "antagonism = 1 - $opinion_factor($SOV)", expected=False)
        own_target("opinion", "antagonism = 1 - $opinion_factor($TAG)", expected=True)
        own_target("force", "$force_assessment_target_into($TAG)", expected=True)
        own_target("rivalry", "$ai_rivalry_modifier_max($SOV, $TAG)", expected=True)
        own_target("friend", "$TAG->is_friend_of_PREV()", expected=True)
        own_target("war_filter", "if TAG->sandbox_war_filter_x():\n          "
                   "$ai_antagonism_modifier($TAG)", expected=False)
        for label, guard in (("force_guard", "and not tag(_tag_)"),
                             ("friend_guard", "not tag(_country_)"),
                             ("trigger_guard", "$is_foreign_friend_of(PREV)")):
            own_target(label, "y()", expected=True, broken_guard=guard)

        def no_war(label: str, reward: str, line: str, expected: bool, extra: str = "") -> None:
            nonlocal failures
            base = root / "no_war" / label / "_sandbox"
            (base / "common/national_focus").mkdir(parents=True)
            (base / "common/national_focus/x.txt").write_text(
                "focus_tree = { country = { modifier = { tag = TAG } } focus = { id = X "
                + extra + " completion_reward = { " + reward + " } } }\n", encoding="utf-8")
            (base / "common/national_focus/x.include").write_text(
                f"  focus[id = X]:\n    available:\n      {line}\n", encoding="utf-8")
            if bool(no_war_problems(base, [base])) != expected:
                print(f"SELFTEST FAIL no_war: {label}")
                failures += 1

        peace = "SOV = { add_opinion_modifier = { target = ROOT modifier = x } }"
        war = "create_wargoal = { target = SOV type = annex_everything }"
        wargoal_gate = "$SOV->can_PREV_get_wargoal_on_THIS()"
        no_war("cooperation", peace, "$not_rival_of_PREV($SOV)", expected=False)
        no_war("gate", peace, wargoal_gate, expected=True)
        no_war("alias_gate", peace, "$can_get_wargoal_on($SPD)", expected=True)
        no_war("support", peace, "$ai_war_support_modifier()", expected=True)
        no_war("antagonism", peace, "$ai_antagonism_modifier($SOV)", expected=True)
        no_war("rivalry", peace, "$ai_rivalry_modifier($SOV)", expected=True)
        no_war("betrayal", peace, "$ai_betrayal_modifier_vs($SOV)", expected=True)
        no_war("war", war, wargoal_gate, expected=False)
        no_war("join_war", "add_to_war = { targeted_alliance = SOV enemy = TUR }", wargoal_gate,
               expected=False)
        no_war("lead", peace, wargoal_gate, expected=False, extra="will_lead_to_war_with = SOV")

        def ungated(label: str, reward: str, available: str, expected: bool) -> None:
            nonlocal failures
            base = root / "ungated_war" / label / "_sandbox"
            (base / "common/national_focus").mkdir(parents=True)
            (base / "common/scripted_triggers").mkdir(parents=True)
            (base / "events").mkdir()
            (base / "common/national_focus/x.txt").write_text(
                "focus_tree = { country = { modifier = { tag = TAG } } focus = { id = X "
                "available = { " + available + " } completion_reward = { " + reward + " } } }\n",
                encoding="utf-8")
            (base / "common/scripted_triggers/x.txt").write_text(
                "gate_x = { SOV = { can_PREV_get_wargoal_on_THIS = yes } }\n", encoding="utf-8")
            (base / "events/x.txt").write_text(
                "country_event = { id = x.1 option = { ROOT = { " + war + " } } option = { } }\n",
                encoding="utf-8")
            if bool(ungated_war_problems(base, [base])) != expected:
                print(f"SELFTEST FAIL ungated_war: {label}")
                failures += 1

        ungated("no_gate", war, "is_subject = no", expected=True)
        ungated("gate", war, "SOV = { can_PREV_get_wargoal_on_THIS = yes }", expected=False)
        ungated("state_gate", war, "64 = { owner = { sandbox_can_ROOT_get_wargoal_on_THIS = yes } }",
                expected=False)
        ungated("scripted_gate", war, "gate_x = yes", expected=False)
        ungated("demand_first", "SOV = { country_event = x.1 }", "is_subject = no", expected=False)
        ungated("tooltip", "effect_tooltip = { " + war + " }", "is_subject = no", expected=False)

        # The subprocess checks are proven against a tree that has nothing they
        # need: no plans, no specs, nothing synced, no includes.
        empty = root / "empty/_sandbox"
        empty.mkdir(parents=True)
        for check in ("economic_posture", "sync", "catalog", "focus_gate"):
            if not CHECKS_BY_NAME[check](empty):
                print(f"SELFTEST FAIL {check}: an empty mod tree was not caught")
                failures += 1

        if not rt56_focus_coverage(mod):
            print("SELFTEST FAIL rt56_focus_coverage: a mod with no includes was not caught")
            failures += 1

    print(f"selftest failures: {failures}")
    return 1 if failures else 0


def main() -> int:
    if "--self-test" in sys.argv:
        return negative_self_test()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    mods = [pathlib.Path(a).resolve() for a in args] or MODS
    problems: list[str] = []
    for mod in mods:
        if not mod.is_dir():
            print("usage: check_acceptance_static.py [mod_dir ...] [--self-test]", file=sys.stderr)
            return 2
        for check, fn in CHECKS:
            found = fn(mod)
            if found:
                problems.append(f"[{check}]")
                problems += found
    for msg in problems:
        print(f"FAIL {msg}")
    print(f"problems: {len(problems)}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
