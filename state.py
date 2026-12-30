#!/usr/bin/env python3
"""Declarative state machines for observation and transition policy.

A state machine is plain config data:

    "state_machines": {
      "miner": {
        "initial": "unknown",
        "states": ["unknown", "mining", "paused", "offline", "stopped"],
        "transitions": {
          "unknown": ["mining", "paused"],
          "mining": ["paused", "offline"]
        },
        "actions": {
          "pause": {"from": ["mining", "unknown"], "to": "paused"}
        },
        "observe": {
          "paused": "paused",
          "online": "mining",
          "default": "unknown"
        }
      }
    }

`observe` maps named boolean signals to a state in key order; the first true
signal wins and `default` is the fallback. Code asks this module for observed
states and allowed actions instead of hardcoding if/elif chains. Operators can
add states, remove actions, or reorder observation rules in their JSON config.
"""
from __future__ import annotations

from copy import deepcopy

ALLOWED_MACHINE_KEYS = {"description", "initial", "states", "transitions", "actions", "observe", "guards"}
ALLOWED_ACTION_KEYS = {"from", "to"}


class StateMachineError(ValueError):
    """Raised when a state, action, or machine definition is invalid."""


def _is_text(value):
    return isinstance(value, str) and bool(value.strip())


def validate_machine(name, spec, errors):
    """Append human-readable validation errors for one state machine."""
    path = f"state_machines.{name}"
    if not _is_text(str(name)):
        errors.append("state_machines: machine names must be non-empty strings")
        return
    if not isinstance(spec, dict):
        errors.append(f"{path}: must be an object")
        return
    for key in spec:
        if key not in ALLOWED_MACHINE_KEYS:
            errors.append(f"{path}.{key}: unknown key (allowed: {', '.join(sorted(ALLOWED_MACHINE_KEYS))})")
    if "description" in spec and not isinstance(spec["description"], str):
        errors.append(f"{path}.description: must be a string")

    states = spec.get("states")
    state_set = set()
    if not isinstance(states, list) or not states:
        errors.append(f"{path}.states: must be a non-empty list of state names")
    else:
        for index, state in enumerate(states):
            if not _is_text(state):
                errors.append(f"{path}.states[{index}]: must be a non-empty string")
            elif state in state_set:
                errors.append(f"{path}.states[{index}]: duplicate state {state!r}")
            else:
                state_set.add(state)

    initial = spec.get("initial")
    if not _is_text(initial):
        errors.append(f"{path}.initial: must be a non-empty state name")
    elif state_set and initial not in state_set:
        errors.append(f"{path}.initial: {initial!r} is not in states")

    transitions = spec.get("transitions")
    if transitions is None:
        transitions = {}
    if not isinstance(transitions, dict):
        errors.append(f"{path}.transitions: must be an object mapping state -> [next states]")
    else:
        for source, targets in transitions.items():
            tpath = f"{path}.transitions.{source}"
            if source not in state_set:
                errors.append(f"{tpath}: source state is not in states")
            if not isinstance(targets, list):
                errors.append(f"{tpath}: must be a list of states")
                continue
            seen = set()
            for index, target in enumerate(targets):
                if not _is_text(target) or target not in state_set:
                    errors.append(f"{tpath}[{index}]: unknown state {target!r}")
                elif target in seen:
                    errors.append(f"{tpath}[{index}]: duplicate transition to {target!r}")
                seen.add(target)

    actions = spec.get("actions")
    if actions is not None:
        if not isinstance(actions, dict):
            errors.append(f"{path}.actions: must be an object mapping action -> {{from, to}}")
        else:
            for action, rule in actions.items():
                apath = f"{path}.actions.{action}"
                if not _is_text(action):
                    errors.append(f"{path}.actions: action names must be non-empty strings")
                    continue
                if not isinstance(rule, dict):
                    errors.append(f"{apath}: must be an object with from and to")
                    continue
                for key in rule:
                    if key not in ALLOWED_ACTION_KEYS:
                        errors.append(f"{apath}.{key}: unknown key (allowed: from, to)")
                sources = rule.get("from")
                if not isinstance(sources, list) or not sources:
                    errors.append(f"{apath}.from: must be a non-empty list of states")
                    sources = []
                for index, source in enumerate(sources):
                    if not _is_text(source) or source not in state_set:
                        errors.append(f"{apath}.from[{index}]: unknown state {source!r}")
                target = rule.get("to")
                if not _is_text(target) or target not in state_set:
                    errors.append(f"{apath}.to: must be one of states")
                elif isinstance(transitions, dict):
                    for source in sources:
                        if source in state_set:
                            allowed = transitions.get(source) or []
                            if (isinstance(allowed, list) and target != source
                                    and target not in allowed):
                                errors.append(
                                    f"{apath}: transition {source} -> {target} is not declared in transitions"
                                )

    guards = spec.get("guards")
    if guards is not None:
        if not isinstance(guards, dict):
            errors.append(f"{path}.guards: must be an object mapping action -> [guard names]")
        else:
            action_names = set(actions) if isinstance(actions, dict) else set()
            for action, names in guards.items():
                gpath = f"{path}.guards.{action}"
                if not _is_text(str(action)):
                    errors.append(f"{path}.guards: action names must be non-empty strings")
                    continue
                if action not in action_names:
                    errors.append(f"{gpath}: unknown action {action!r}")
                if not isinstance(names, list):
                    errors.append(f"{gpath}: must be a list of guard names")
                    continue
                seen = set()
                for index, name in enumerate(names):
                    if not _is_text(name):
                        errors.append(f"{gpath}[{index}]: must be a non-empty string")
                    elif name in seen:
                        errors.append(f"{gpath}[{index}]: duplicate guard {name!r}")
                    else:
                        seen.add(name)

    observe_rules = spec.get("observe")
    if observe_rules is not None:
        if not isinstance(observe_rules, dict) or not observe_rules:
            errors.append(f"{path}.observe: must be a non-empty object mapping signal -> state")
        else:
            for signal, state in observe_rules.items():
                if not _is_text(signal):
                    errors.append(f"{path}.observe: signal names must be non-empty strings")
                elif not _is_text(state) or (state_set and state not in state_set):
                    errors.append(f"{path}.observe.{signal}: unknown state {state!r}")
            if "default" not in observe_rules:
                errors.append(f"{path}.observe: requires a 'default' state")


def validate_state_machines(machines, errors):
    """Validate the whole state_machines config section."""
    if not isinstance(machines, dict) or not machines:
        errors.append("state_machines: must be a non-empty object")
        return
    for name, spec in machines.items():
        validate_machine(name, spec, errors)


class StateMachine:
    """A validated state machine loaded from config."""

    def __init__(self, name, spec):
        self.name = str(name)
        self.spec = deepcopy(spec)
        self.initial = self.spec.get("initial")
        self.states = tuple(self.spec.get("states") or [])
        self._state_set = set(self.states)
        self.transitions = {
            state: tuple(self.spec.get("transitions", {}).get(state) or [])
            for state in self.states
        }
        self.actions = deepcopy(self.spec.get("actions") or {})
        self.guards = {
            action: tuple(names or [])
            for action, names in (self.spec.get("guards") or {}).items()
            if isinstance(names, list)
        }
        self.observe_rules = list((self.spec.get("observe") or {}).items())

    def _check_state(self, state):
        if state not in self._state_set:
            raise StateMachineError(f"{self.name}: unknown state {state!r}")

    def next_states(self, state):
        self._check_state(state)
        return list(self.transitions.get(state) or ())

    def can(self, current, target):
        self._check_state(current)
        self._check_state(target)
        return target in self.transitions.get(current, ())

    def transition(self, current, target):
        self._check_state(current)
        self._check_state(target)
        if target not in self.transitions.get(current, ()):
            raise StateMachineError(
                f"{self.name}: transition {current!r} -> {target!r} is not allowed"
            )
        return target

    def action_rule(self, action):
        rule = self.actions.get(action)
        if not isinstance(rule, dict):
            raise StateMachineError(f"{self.name}: unknown action {action!r}")
        return rule

    def guards_for(self, action):
        """Guard names required before an action may apply (may be empty)."""
        self.action_rule(action)
        return list(self.guards.get(action) or ())

    def action(self, current, action):
        self._check_state(current)
        rule = self.action_rule(action)
        if current not in (rule.get("from") or []):
            raise StateMachineError(
                f"{self.name}: action {action!r} is not allowed from state {current!r}"
            )
        target = rule.get("to")
        if target == current:
            return target
        return self.transition(current, target)

    def allowed_actions(self, current):
        self._check_state(current)
        return sorted(
            action for action, rule in self.actions.items()
            if isinstance(rule, dict) and current in (rule.get("from") or [])
        )

    def observe(self, signals):
        """Return the first matching observed state, or the default state."""
        signals = signals if isinstance(signals, dict) else {}
        default = self.initial
        for signal, state in self.observe_rules:
            if signal == "default":
                default = state
                continue
            if signals.get(signal):
                self._check_state(state)
                return state
        self._check_state(default)
        return default

    def describe(self):
        data = {
            "initial": self.initial,
            "states": list(self.states),
            "transitions": {k: list(v) for k, v in self.transitions.items()},
            "actions": deepcopy(self.actions),
            "observe": deepcopy(dict(self.observe_rules)),
        }
        if isinstance(self.spec.get("description"), str):
            data["description"] = self.spec["description"]
        if self.guards:
            data["guards"] = {k: list(v) for k, v in self.guards.items()}
        return data


def get_machine(machines, name):
    if not isinstance(machines, dict) or name not in machines:
        raise StateMachineError(f"unknown state machine: {name}")
    spec = machines[name]
    if not isinstance(spec, dict):
        raise StateMachineError(f"state_machines.{name}: must be an object")
    return StateMachine(name, spec)


def observe(machines, name, signals):
    return get_machine(machines, name).observe(signals)


def transition(machines, name, current, target):
    return get_machine(machines, name).transition(current, target)


def action_target(machines, name, action):
    return get_machine(machines, name).action_rule(action).get("to")


def allowed_actions(machines, name, current):
    return get_machine(machines, name).allowed_actions(current)


def describe_all(machines):
    return {name: get_machine(machines, name).describe() for name in sorted(machines or {})}


DEFAULT_STATE_MACHINES = {
    "miner": {
        "description": "Observed miner state and the policy for miner control actions.",
        "initial": "unknown",
        "states": ["unknown", "mining", "paused", "offline", "stopped"],
        "transitions": {
            "unknown": ["mining", "paused", "offline", "stopped"],
            "mining": ["paused", "offline", "stopped", "unknown"],
            "paused": ["mining", "offline", "stopped", "unknown"],
            "offline": ["mining", "paused", "stopped", "unknown"],
            "stopped": ["mining", "paused", "unknown"],
        },
        "actions": {
            "start": {"from": ["paused", "offline", "stopped", "unknown"], "to": "mining"},
            "resume": {"from": ["paused", "stopped", "unknown"], "to": "mining"},
            "stop": {"from": ["mining", "paused", "offline"], "to": "stopped"},
            "pause": {"from": ["mining", "unknown"], "to": "paused"},
            "evict": {"from": ["mining", "paused", "unknown"], "to": "paused"},
            "restart": {"from": ["mining", "paused", "offline", "stopped", "unknown"], "to": "mining"},
        },
        "observe": {
            "paused": "paused",
            "online": "mining",
            "reachable": "offline",
            "default": "unknown",
        },
    },
    "workload": {
        "description": "Observed k3s Deployment state for miners and AI workloads; "
                       "start/stop also gate the Strata inference hosts.",
        "initial": "unknown",
        "states": ["unknown", "active", "paused", "inactive"],
        "transitions": {
            "unknown": ["active", "paused", "inactive"],
            "active": ["paused", "inactive", "unknown"],
            "paused": ["active", "inactive", "unknown"],
            "inactive": ["active", "paused", "unknown"],
        },
        # Strata actions map onto this machine (no third machine): start brings
        # an endpoint up, stop brings it down. `strata-control` and the MCP
        # `strata_control` tool gate through `action_target(..., "workload", …)`.
        "actions": {
            "start": {"from": ["inactive", "paused", "unknown"], "to": "active"},
            "stop": {"from": ["active", "paused", "unknown"], "to": "inactive"},
        },
        "observe": {
            "paused": "paused",
            "ready": "active",
            "pending": "inactive",
            "default": "unknown",
        },
    },
    "reconcile": {
        "description": "Read-only reconciliation verdict.",
        "initial": "unknown",
        "states": ["unknown", "clean", "drifted", "unavailable"],
        "transitions": {
            "unknown": ["clean", "drifted", "unavailable"],
            "unavailable": ["clean", "drifted", "unknown"],
            "drifted": ["clean", "unavailable", "unknown"],
            "clean": ["drifted", "unavailable", "unknown"],
        },
        "observe": {
            "unavailable": "unavailable",
            "drifted": "drifted",
            "clean": "clean",
            "default": "unknown",
        },
    },
    "swap": {
        "description": "Universal swap state machine: stage, prove, shift, drain, promote, or roll back. Guards fail closed.",
        "initial": "stable_old",
        "states": [
            "stable_old", "staged", "proved", "shifting",
            "draining_old", "stable_new", "rolling_back", "failed_safe",
        ],
        "transitions": {
            "stable_old": ["staged"],
            "staged": ["proved", "rolling_back", "failed_safe"],
            "proved": ["shifting", "rolling_back", "failed_safe"],
            "shifting": ["draining_old", "rolling_back", "failed_safe"],
            "draining_old": ["stable_new", "rolling_back", "failed_safe"],
            "stable_new": ["staged", "rolling_back"],
            "rolling_back": ["stable_old", "failed_safe"],
            "failed_safe": ["stable_old", "rolling_back"],
        },
        "actions": {
            "stage": {"from": ["stable_old", "stable_new"], "to": "staged"},
            "prove": {"from": ["staged"], "to": "proved"},
            "shift": {"from": ["proved"], "to": "shifting"},
            "drain": {"from": ["shifting"], "to": "draining_old"},
            "promote": {"from": ["draining_old"], "to": "stable_new"},
            "rollback": {
                "from": ["staged", "proved", "shifting", "draining_old", "stable_new", "failed_safe"],
                "to": "rolling_back",
            },
            "fail": {
                "from": ["staged", "proved", "shifting", "draining_old", "rolling_back"],
                "to": "failed_safe",
            },
            "reset": {"from": ["rolling_back", "failed_safe"], "to": "stable_old"},
        },
        "guards": {
            "stage": ["new_version_staged"],
            "prove": ["readiness_proved"],
            "shift": ["rollback_written"],
            "drain": ["new_accepts_work", "old_stopped_accepting"],
            "promote": ["old_drained", "resource_released"],
            "rollback": ["rollback_target_proved"],
            "fail": [],
            "reset": [],
        },
    },
}
