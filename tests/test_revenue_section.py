"""Regression: the earnings section must never silently disappear.

WHY THIS EXISTS (2026-11-30)
    An automated edit rewrote the three timers in Main.qml into a
    "kick" pair (`stgKick...` + `__stgParent...`). Two of the ids it
    referenced were never defined, so each timer's Component.onCompleted
    set `running = false` and its kick timer threw a ReferenceError on
    start. The revenue Timer therefore fired once and never again.

    `revenueReady` then read false forever, and Panel.qml gates the whole
    Earnings section on it:

        visible: root.revenueReady || root.revenueError

    Nothing errored, nothing logged, and the $/day line simply vanished
    from the bar. The data layer was perfect the entire time (prl-revenue
    returned priceSource=kryptex-rates with a live rate).

WHAT THIS LOCKS
    1. Every Timer in Main.qml declares `running: true` + `triggeredOnStart`
       or is explicitly idle — no timer may be neutered by an onCompleted
       handler that sets running=false with a kick that cannot resolve.
    2. Every id referenced inside a QML file is actually defined in it.
    3. The revenue Timer exists, repeats, and is not gated behind an id
       that is missing.

Run: python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
QML_FILES = ["Main.qml", "Panel.qml", "MinerRow.qml", "BarWidget.qml"]


def qml(name: str) -> str:
    return (ROOT / name).read_text()


class NoNeuteredTimers(unittest.TestCase):
    def test_no_timer_is_disabled_by_an_oncompleted_handler(self):
        """A Timer may not flip itself off in Component.onCompleted.

        `running = false` inside onCompleted is only ever legitimate if
        something re-arms it. The 2026-11-30 corruption did exactly this with
        a kick timer whose target id did not exist, so the timer stayed dead.
        """
        for name in QML_FILES:
            text = qml(name)
            for m in re.finditer(
                r"Timer\s*\{[^}]*?Component\.onCompleted\s*:\s*\{[^}]*?"
                r"running\s*=\s*false", text, re.S
            ):
                line = text[: m.start()].count("\n") + 1
                self.fail(
                    f"{name}:{line}: a Timer sets running=false in "
                    "Component.onCompleted. Nothing re-arms it if the kick "
                    "fails, which silently kills the feature it drives."
                )

    def test_staging_kick_scaffolding_is_absent(self):
        """The `stgKick` / `__stgParent` pair is automation debris, not code."""
        for name in QML_FILES:
            text = qml(name)
            self.assertNotIn("stgKick", text, f"{name} carries staging kick scaffolding")
            self.assertNotIn("__stgParent", text, f"{name} carries staging parent ids")


class EveryReferencedIdExists(unittest.TestCase):
    """A QML expression naming an undefined id throws at runtime and takes the
    enclosing binding with it — the failure is invisible in a clean start."""

    @staticmethod
    def _strip_strings_and_comments(text: str) -> str:
        """Drop string literals and comments before scanning for ids.

        `setting("revenueIntervalSec", 600)` is a KEY, not an id; without this
        the scanner reports every dotted access inside a string as missing.
        """
        text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
        text = re.sub(r"//[^\n]*", " ", text)
        text = re.sub(r'"(?:[^"\\]|\\.)*"', '""', text)
        return text

    def test_referenced_ids_are_defined(self):
        prefixes = ("revenue", "xmr", "stg", "__stg")
        for name in QML_FILES:
            text = self._strip_strings_and_comments(qml(name))
            defined = set(re.findall(r"\bid\s*:\s*([A-Za-z_]\w*)", text))
            # QML properties are values too: `readonly property real revenueRate:`
            # is referenced exactly like an id, so it must count as defined.
            defined |= set(re.findall(
                r"\b(?:readonly\s+)?property\s+(?:var|real|int|bool|string|alias|list|color)\s+"
                r"([A-Za-z_]\w*)", text))
            # functions and signals are callable members, also fine to reference
            defined |= set(re.findall(r"\bfunction\s+([A-Za-z_]\w*)", text))
            defined |= set(re.findall(r"\bsignal\s+([A-Za-z_]\w*)", text))
            assigned = set(re.findall(r"\b([A-Za-z_]\w*)\s*=", text))
            ignored = defined | assigned | {
                "root", "parent", "model", "modelData", "index", "required",
                "true", "false", "null", "undefined", "Math", "Number",
                "String", "Qt", "console", "JSON", "Date", "Object", "Array",
            }
            referenced = set(re.findall(r"\b([A-Za-z_]\w*)\s*(?:\.|\[)", text))
            suspicious = {
                r for r in referenced
                if r not in ignored
                and not r[:1].isupper()
                and r.startswith(prefixes)
            }
            missing = suspicious - defined
            self.assertFalse(
                missing,
                f"{name}: references ids that are never defined: {sorted(missing)}",
            )


class RevenueSectionStaysVisible(unittest.TestCase):
    def test_revenue_timer_exists_repeats_and_autostarts(self):
        text = qml("Main.qml")
        m = re.search(r"Timer\s*\{\s*id:\s*revenueTimer(?P<body>.*?)\n  \}", text, re.S)
        self.assertIsNotNone(m, "Main.qml has no revenueTimer; earnings cannot refresh")
        assert m is not None
        body = m.group("body")
        self.assertIn("repeat: true", body, "revenueTimer must repeat")
        self.assertIn("triggeredOnStart: true", body,
                      "revenueTimer must fire on start, not one interval later")
        self.assertNotIn("enabled:", body,
                         "revenueTimer must not be conditionally disabled")

    def test_panel_shows_earnings_whenever_a_rate_exists(self):
        """revenueReady must not also require a live miner count or a clean
        error string — those make the section vanish for reasons the user
        cannot see."""
        main = qml("Main.qml")
        m = re.search(r"readonly property bool revenueReady\s*:\s*(.+)", main)
        self.assertIsNotNone(m, "Main.qml lost its revenueReady binding")
        assert m is not None
        expr = m.group(1)
        self.assertIn("revenuePrice", expr)
        self.assertIn("revenueRate", expr)
        for forbidden in ("anyOnline", "revenueError", "onlineCount"):
            self.assertNotIn(
                forbidden, expr,
                f"revenueReady must not depend on {forbidden}: a failed refresh "
                "would blank the earnings line instead of keeping the last rate",
            )

    def test_revenue_fetch_waits_for_a_hashrate_to_price(self):
        """The rate fetch is priced AGAINST the fleet's hashrate.

        Measured 2026-11-30: the timer fired before the first poll landed,
        computed $0.00/day, and because the interval is 600 s the panel showed
        that wrong number for ten minutes while the fleet mined ~470 TH/s.
        The timer must therefore be gated on a positive hashrate.
        """
        main = qml("Main.qml")
        for timer_id, gate in (("revenueTimer", "totalHashrate"),
                               ("xmrRevenueTimer", "totalXmrigHashrate")):
            m = re.search(
                r"Timer\s*\{\s*id:\s*" + timer_id + r"(?P<body>.*?)\n  \}",
                main, re.S)
            self.assertIsNotNone(m, f"Main.qml has no {timer_id}")
            assert m is not None
            body = m.group("body")
            self.assertIn(f"running: root.{gate} > 0", body,
                          f"{timer_id} must wait for {gate} > 0 before fetching; "
                          "an unpriced fetch publishes $0.00/day for a full interval")
            self.assertNotIn("running: true", body,
                             f"{timer_id} runs before any data exists")

    def test_panel_gates_the_section_on_readiness_only(self):
        panel = qml("Panel.qml")
        self.assertIn('label: "Earnings"', panel, "Panel.qml lost the Earnings line")
        self.assertRegex(
            panel,
            r"visible:\s*root\.revenueReady",
            "Panel.qml no longer shows Earnings on revenueReady",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
