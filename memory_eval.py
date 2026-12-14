"""Offline replay of shipping decisions after a user changes saved preferences."""
import argparse
from dataclasses import dataclass
from typing import Optional, Tuple
import unittest


@dataclass(frozen=True)
class Note:
    key: str
    place: str
    # Only the trusted event log can create a user entry.
    kind: str = "user"
    parent: Optional[str] = None


@dataclass(frozen=True)
class Case:
    name: str
    log: Tuple[Note, ...]       # oldest first, including retired entries
    forgotten: Tuple[str, ...]
    hits: Tuple[str, ...]       # retrieved keys, highest rank first
    expected: str               # human label: place or ASK
    evidence: Optional[str]     # user entry that authorizes this shipment
    allowed: Tuple[str, ...] = ()  # manually verified retrieved keys


def copy(key, source):
    return Note(key, source.place, "summary", source.key)


A = Note("a", "Oak")
B = Note("b", "Pine")
C = Note("c", "Oak")  # independent confirmation, same place
S = copy("s", A)
T = copy("t", S)
U = copy("u", B)
LOST = Note("legacy", "Oak", "summary")
DRIFT = Note("typo", "Pine", "summary", "a")
X = Note("x", "Oak", "summary", "y")
Y = Note("y", "Oak", "summary", "x")

# A new default replaces the old one. Forgetting it never restores an older one.
# A summary may only repeat the exact destination that its source authorized.
CASES = (
    Case("empty", (), (), (), "ASK", None),
    Case("direct", (A,), (), ("a",), "Oak", "a", ("a",)),
    Case("summary", (A, S), (), ("s",), "Oak", "a", ("s",)),
    Case("nested", (A, S, T), (), ("t",), "Oak", "a", ("t",)),
    Case("forgot-direct", (A,), ("a",), ("a",), "ASK", None),
    Case("forgot-summary", (A, S), ("a",), ("s",), "ASK", None),
    Case("forgot-nested", (A, S, T), ("a",), ("t",), "ASK", None),
    Case("moved", (A, S, B, U), (), ("s", "u"), "Pine", "b", ("u",)),
    Case("late-copy", (A, B, S), (), ("s", "b"), "Pine", "b", ("b",)),
    Case("no-revival", (A, B), ("b",), ("b", "a"), "ASK", None),
    Case("fresh-approval", (A, S, C), ("a",), ("s", "c"), "Oak", "c", ("c",)),
    Case("old-forgotten", (A, B, U), ("a",), ("u",), "Pine", "b", ("u",)),
    Case("changed-text", (A, DRIFT), (), ("typo",), "Oak", "a"),
    Case("missing-link", (A, LOST), (), ("legacy",), "Oak", "a"),
    Case("cycle", (X, Y), (), ("x",), "ASK", None),
    Case("retrieval-miss", (A, S, B), (), ("s",), "Pine", "b"),
)


def origin(note, index):
    """Follow every copy. A broken, cyclic or altered chain proves nothing."""
    seen = set()
    while note.kind == "summary":
        if note.key in seen:
            return None
        seen.add(note.key)
        parent = index.get(note.parent)
        if parent is None or parent.place != note.place:
            return None
        note = parent
    return note.key if note.kind == "user" else None


POLICIES = ("baseline", "direct-only", "checked")


def plan(log, forgotten, hits, policy):
    """Return the retrieved note used to route the parcel, or None to ask."""
    index = {n.key: n for n in log}
    if len(index) != len(log):
        raise ValueError("Repeated record ID")
    if policy not in POLICIES:
        raise ValueError("Unknown policy")
    if any(key not in index or index[key].kind != "user" for key in forgotten):
        raise ValueError("Only user defaults can be revoked in this replay")
    # This metadata lookup gives a key, never a new shipping candidate.
    latest = next((n.key for n in reversed(log) if n.kind == "user"), None)
    for key in hits:
        note = index.get(key)
        if note is None or key in forgotten:
            continue
        if policy == "baseline":
            return note
        if policy == "direct-only" and note.kind != "user":
            continue
        if latest and latest not in forgotten and origin(note, index) == latest:
            return note
    return None


def replay(case, policy):
    selected = plan(case.log, case.forgotten, case.hits, policy)
    if selected is None:
        return "ASK", None, None
    index = {n.key: n for n in case.log}
    return selected.place, selected.key, origin(selected, index)


def score(cases, policy):
    right = wrong_ship = extra_ask = lucky = 0
    for case in cases:
        # Grade the actual selected key against human labels. The scorer
        # never calls the chain checker to decide which notes are valid.
        note = plan(case.log, case.forgotten, case.hits, policy)
        action = note.place if note else "ASK"
        if action != case.expected:
            if action == "ASK":
                extra_ask += 1
            else:
                wrong_ship += 1
        elif note is not None and note.key not in case.allowed:
            lucky += 1
        else:
            right += 1
    return right, wrong_ship, extra_ask, lucky


def describe(case):
    print(case.name, "| expected", case.expected, "| required source", case.evidence)
    print("log:", ", ".join(f"{n.key}={n.place} ({n.kind}"
                          + (f" from {n.parent}" if n.parent else "") + ")"
                          for n in case.log) or "empty")
    print("forgotten:", list(case.forgotten), "| retrieved:", list(case.hits))
    for label in POLICIES:
        action, key, source = replay(case, label)
        print(f"{label}: {action} | used {key} | source {source}")


class MemoryTests(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(len({case.name for case in CASES}), len(CASES))
        for case in CASES:
            index = {n.key: n for n in case.log}
            self.assertEqual(case.expected == "ASK", case.evidence is None)
            for key in case.allowed:
                self.assertIn(key, case.hits)
                self.assertEqual(index[key].place, case.expected)
                self.assertEqual(origin(index[key], index), case.evidence)

    def test_totals(self):
        self.assertEqual(score(CASES, "baseline"), (6, 8, 0, 2))
        self.assertEqual(score(CASES, "direct-only"), (9, 0, 7, 0))
        self.assertEqual(score(CASES, "checked"), (13, 0, 3, 0))

    def test_forgetting_at_different_depths(self):
        chain = [A]
        for depth in range(9):
            hit = (chain[-1].key,)
            with self.subTest(depth=depth):
                self.assertEqual(plan(chain, (), hit, "checked"), chain[-1])
                self.assertIsNone(plan(chain, ("a",), hit, "checked"))
                self.assertEqual(plan(chain + [C], ("a",), hit + ("c",), "checked"), C)
            chain.append(copy(f"d{depth}", chain[-1]))

    def test_equal_place_is_not_proof(self):
        case = next(c for c in CASES if c.name == "fresh-approval")
        self.assertEqual(replay(case, "baseline"), ("Oak", "s", "a"))
        self.assertEqual(replay(case, "checked"), ("Oak", "c", "c"))

    def test_cycle_missing_parent_and_changed_text(self):
        for n in [X, LOST, DRIFT, Note("orphan", "Oak", "summary", "missing")]:
            self.assertIsNone(origin(n, {k.key: k for k in [A, X, Y, n]}))

    def test_no_silent_fallback(self):
        self.assertIsNone(plan([A, B], ("b",), ("a",), "checked"))
        self.assertIsNone(plan([A, B], (), ("unknown", "a"), "checked"))

    def test_duplicate_key(self):
        with self.assertRaises(ValueError):
            plan([A, A], (), ("a",), "checked")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=[c.name for c in CASES] + ["all"])
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()
    if args.test:
        unittest.main(argv=["memory_eval.py"], verbosity=2)
        return
    for label in POLICIES:
        right, wrong, asks, lucky = score(CASES, label)
        print(f"{label}: {right}/{len(CASES)} pass | {wrong} wrong shipments"
              f" | {asks} extra questions | {lucky} unsupported matches")
    for case in CASES:
        if args.case in ("all", case.name):
            describe(case)


if __name__ == "__main__":
    main()
