pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

// ONE row per k3s AI workload (a model server the panel can control), the
// same contract as MinerRow in a compact single line: state pill · workload
// id · optional switch chip · async checkbox.
//
// Geometry and colour are the panel's ONE row spec (written down in
// MinerRow.qml): the same glass row card (radius +3, 0.045/0.022 fill),
// Style.spacing.lg padding and Style.space(10) inset, the same one-word pill
// (accent active, dim paused, urgent down) and the same control lane spacing. This row is COMPACT only in that it is one line — not in a
// different set of numbers, which is what it used to be.
//
// The checkbox shows the workload's DESIRED state — its Deployment spec,
// `!paused` — so a transient outage keeps the box checked while the workload
// self-heals. Flipping it OFF (a stop) asks for one more click first; the
// chip (model switch for variants that share one GPU) ALWAYS asks, because
// it starts one variant and stops its sibling. Both confirm states expire
// after 5 s. `busy` shows a pending mark and swallows further clicks, and
// the row settles when the next poll lands — never optimistically.
//
// Unknown (no apiserver answered) hides every control: the action would
// travel the same API the poll just failed to reach.
Item {
  id: root

  required property var workload
  // The sibling variant a switch would start (Model.switchOffer); null when
  // this row has no switch offer — the chip then renders nothing.
  property var switchTo: null
  // Tooltip detail, formatted by the Panel (llmDetail/mediaDetail over the
  // workload probe record) so number/state formatting stays in one place.
  property string detailText: ""
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  readonly property color accent: Commons.Color.accent
  property string fontFamily: Style.font.family
  property bool busy: false
  // What the in-flight action is ("Stopping…"), so the row can say it.
  property string pendingText: ""

  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property string stateLabel: Model.aiStateLabel(root.workload)
  readonly property bool online: root.stateLabel === "active"
  readonly property bool paused: root.stateLabel === "paused"
  // Nobody answered about this workload: state is unknown, not stopped.
  readonly property bool unknown: root.stateLabel === "unknown"
  readonly property bool controllable: !!root.workload
    && root.workload.controllable !== false && !root.unknown
  readonly property bool chipVisible: root.switchTo !== null && !root.unknown && root.controllable

  // Inline live activity for workloads that publish it (HyperQwen/vLLM:
  // profile + request count). Empty on every other row, so their grid
  // does not change.
  readonly property var probeData: root.workload && root.workload.probe ? root.workload.probe : ({})
  readonly property bool hasLiveProbe: String(root.probeData.type || "") === "vllm"
    || root.probeData.requestsRunning !== undefined
    || (root.workload && root.workload.requestsRunning !== undefined)
  readonly property string activityText: {
    if (!root.workload) return ""
    var prof = String(root.workload.profile || "")
    if (prof === "" && !root.hasLiveProbe) return ""
    var parts = []
    if (prof !== "") parts.push(prof)
    if (root.unknown) return parts.join(" · ")
    if (root.paused) {
      parts.push("paused")
      return parts.join(" · ")
    }
    var p = root.probeData || ({})
    var running = Number(p.requestsRunning !== undefined ? p.requestsRunning
      : (root.workload.requestsRunning !== undefined ? root.workload.requestsRunning : 0))
    var waiting = Number(p.requestsWaiting !== undefined ? p.requestsWaiting
      : (root.workload.requestsWaiting !== undefined ? root.workload.requestsWaiting : 0))
    if (p.health === true) {
      parts.push(running > 0 ? running + " req" : "idle")
      if (waiting > 0) parts.push(waiting + " queued")
    } else if (root.hasLiveProbe) {
      parts.push("probe down")
    }
    return parts.join(" · ")
  }
  readonly property bool hasActivityText: root.activityText !== ""

  // Fixed two-slot control lane, mirroring MinerRow. Both slots stay reserved
  // when hidden: a switch chip or checkbox appearing could otherwise squeeze
  // the identity column sideways and make the rows look like they overlap.
  readonly property int controlBoxSize: Math.max(22, Math.round(Style.spacing.controlHeight * 0.55))
  readonly property int controlsLaneWidth: controlBoxSize * 2 + Style.spacing.sm

  // MinerRow's wording and colours: paused is stated (dim), not flagged; a
  // row that should run and does not — or one nobody could be asked about —
  // is the failure.
  readonly property color stateColor: root.online ? root.accent : (root.paused ? root.dim : root.urgent)
  readonly property bool stateFlagged: !root.online && !root.paused

  signal toggleRequested()
  signal switchRequested()

  // Stopping is deliberate (same rule as the miners): the first click ARMS
  // the stop, a second within 5 s commits, and an expired arm cancels.
  property bool stopConfirm: false
  // The switch chip always arms first: it stops the running variant, so it
  // is a stop-class action even when the target is already up.
  property bool switchConfirm: false

  function wouldStop() {
    if (!root.workload) return false
    return !root.paused
  }

  function requestToggle() {
    if (root.busy || !root.controllable) return
    if (root.wouldStop() && !root.stopConfirm) {
      root.stopConfirm = true
      stopConfirmTimer.restart()
      return
    }
    root.stopConfirm = false
    root.toggleRequested()
  }

  function requestSwitch() {
    if (root.busy || !root.chipVisible) return
    if (!root.switchConfirm) {
      root.switchConfirm = true
      switchConfirmTimer.restart()
      return
    }
    root.switchConfirm = false
    root.switchRequested()
  }

  Timer {
    id: stopConfirmTimer
    interval: 5000
    repeat: false
    onTriggered: root.stopConfirm = false
  }

  Timer {
    id: switchConfirmTimer
    interval: 5000
    repeat: false
    onTriggered: root.switchConfirm = false
  }

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  implicitHeight: headline.implicitHeight + Style.spacing.lg * 2

  BorderSurface {
    anchors.fill: parent
    radius: Style.cornerRadius + Style.space(3)
    // Paused and idle rows recede rather than disappear: a stopped model
    // server is still a fact about the fleet.
    color: root.alpha(root.foreground, root.online ? 0.045 : 0.022)
    borderSpec: Border.none()
  }

  // ---- State, identity, switch chip, control ------------------------
  Item {
    id: headline
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    anchors.leftMargin: Style.space(10)
    anchors.rightMargin: Style.space(10)
    // The controls are `controlsLane` (declared below); naming a row that no
    // longer exists made this binding throw a ReferenceError on every
    // evaluation, so the row's height never resolved from its own content.
    implicitHeight: Math.max(statePill.implicitHeight, nameText.implicitHeight,
                             controlsLane.implicitHeight)

    BorderSurface {
      id: statePill
      anchors.left: parent.left
      anchors.verticalCenter: parent.verticalCenter
      // The same fixed-width pill as the miner rows, so the identity column
      // never shifts sideways when a workload pauses or drops.
      implicitWidth: Style.space(58)
      implicitHeight: statePillText.implicitHeight + Style.space(4)
      radius: height / 2
      color: root.alpha(root.stateColor, root.online ? 0.12 : (root.paused ? 0.08 : 0.12))
      borderSpec: root.stateFlagged
        ? Border.flat(root.alpha(root.urgent, 0.35), 1)
        : Border.none()

      Text {
        id: statePillText
        anchors.centerIn: parent
        width: Math.max(0, parent.width - Style.space(8))
        horizontalAlignment: Text.AlignHCenter
        elide: Text.ElideRight
        text: root.busy && root.pendingText !== "" ? root.pendingText : root.stateLabel
        color: root.busy && root.pendingText !== "" ? root.dim : root.stateColor
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: root.online
        textFormat: Text.PlainText
      }
    }

    // The workload id IS the k8s Deployment name — the precise, actionable
    // identity. The human label, card and loaded model live in the tooltip.
    Text {
      id: nameText
      anchors.left: statePill.right
      anchors.right: root.hasActivityText ? activityLabel.left : controlsLane.left
      anchors.leftMargin: Style.spacing.md
      anchors.rightMargin: root.hasActivityText ? Style.spacing.sm : Style.spacing.md
      anchors.verticalCenter: parent.verticalCenter
      text: root.workload ? String(root.workload.id || "") : ""
      color: root.online ? root.foreground : root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      font.bold: true
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Text {
      id: activityLabel
      visible: root.hasActivityText
      anchors.right: controlsLane.left
      anchors.rightMargin: Style.spacing.md
      anchors.verticalCenter: parent.verticalCenter
      text: root.activityText
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Item {
      id: controlsLane
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      width: root.controlsLaneWidth
      implicitHeight: root.controlBoxSize

      // ---- Model switch (only for variants sharing one GPU) ---------
      Item {
        id: chip
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        visible: root.chipVisible
        width: root.controlBoxSize
        height: root.controlBoxSize
        opacity: root.busy ? 0.55 : 1

        BorderSurface {
          anchors.fill: parent
          radius: Style.cornerRadius + Style.space(2)
          color: root.alpha(root.foreground, chipMouse.containsMouse ? 0.10 : 0.035)
          borderSpec: root.switchConfirm
            ? Border.flat(root.alpha(root.urgent, 0.75), 1)
            : Border.flat(root.alpha(root.foreground, 0.22), 1)

          Text {
            id: chipText
            anchors.centerIn: parent
            width: Math.max(0, parent.width - Style.space(6))
            elide: Text.ElideRight
            text: root.busy
              ? (root.pendingText !== "" ? root.pendingText : "…")
              : (root.switchConfirm
                ? "switch?"
                : "→ " + Model.switchLabel(root.switchTo))
            color: root.switchConfirm ? root.urgent : (chipMouse.containsMouse ? root.foreground : root.dim)
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: root.switchConfirm
            textFormat: Text.PlainText
          }
        }

        MouseArea {
          id: chipMouse
          anchors.fill: parent
          hoverEnabled: true
          cursorShape: Qt.PointingHandCursor
          onClicked: root.requestSwitch()
        }
      }

      // ---- Async checkbox (the miner rows' control) -----------------
      Item {
        id: control
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        visible: root.controllable
        readonly property int boxSize: root.controlBoxSize
        readonly property bool checked: !!root.workload
          && (root.workload.managed ? !root.workload.paused : root.online)
        implicitWidth: boxSize
        implicitHeight: boxSize

        BorderSurface {
          id: box
          anchors.fill: parent
          radius: Style.cornerRadius + Style.space(2)
          color: control.checked
            ? root.alpha(root.accent, controlMouse.containsMouse ? 0.28 : 0.20)
            : root.alpha(root.foreground, controlMouse.containsMouse ? 0.10 : 0.035)
          borderSpec: root.stopConfirm
            ? Border.flat(root.alpha(root.urgent, 0.75), 1)
            : control.checked
              ? Border.flat(root.alpha(root.accent, 0.62), 1)
              : Border.flat(root.alpha(root.foreground, 0.22), 1)
          opacity: root.busy ? 0.55 : 1

          Behavior on color { ColorAnimation { duration: Style.duration(120) } }

          Text {
            anchors.centerIn: parent
            // The pending mark keeps the box honest while the helper runs:
            // the tick appears only once the poller confirms the new state.
            // "!" is the armed-to-stop state — a second click commits.
            text: root.busy ? "…" : (root.stopConfirm ? "!" : (control.checked ? "\u{F012C}" : "\u{F040A}"))
            color: root.busy ? root.dim
              : (root.stopConfirm ? root.urgent
                : (control.checked ? root.foreground : root.alpha(root.foreground, 0.62)))
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
            font.bold: true
            textFormat: Text.PlainText
          }
        }

        MouseArea {
          id: controlMouse
          anchors.fill: parent
          hoverEnabled: true
          cursorShape: Qt.PointingHandCursor
          onClicked: root.requestToggle()
        }
      }
    }
  }

  MouseArea {
    id: hover
    anchors.fill: parent
    hoverEnabled: true
    acceptedButtons: Qt.NoButton
  }

  PanelToolTip {
    visible: hover.containsMouse
    fontFamily: root.fontFamily
    text: {
      if (!root.workload) return ""
      var lines = []
      lines.push(String(root.workload.host || "") + " · " + String(root.workload.label || "")
        + "  ·  " + String(root.workload.ns || "") + "/" + String(root.workload.deploy || ""))
      if (root.online)
        lines.push("ready " + Number(root.workload.ready || 0) + "/" + Number(root.workload.desired || 0)
          + "  ·  " + String(root.workload.gpu || ""))
      else if (root.paused)
        lines.push("Paused — deployment scaled to 0")
      else if (root.unknown)
        lines.push("no apiserver answered — control hidden until one does")
      else
        lines.push("should be running — not ready")
      if (root.detailText !== "") lines.push(root.detailText)
      // HyperQwen profile/mode (from poll.py env read; empty elsewhere).
      var prof = String(root.workload.profile || "")
      var smode = String(root.workload.servingMode || "")
      if (prof !== "" || smode !== "")
        lines.push("profile " + (prof !== "" ? prof : "?") + (smode !== "" ? " · " + smode : ""))
      // A static card fact the reader needs before flipping the row (e.g.
      // the nexus 3060 Ti's arbitration by the pause machinery).
      if (String(root.workload.hint || "") !== "") lines.push(String(root.workload.hint))
      if (root.chipVisible && root.switchTo)
        lines.push((root.switchConfirm ? "click again to switch — " : "switch: ")
          + "stop " + String(root.workload.id || "") + ", start " + String(root.switchTo.id || ""))
      else if (!root.controllable && !root.unknown)
        lines.push("read-only: GPU workloads start/stop only through the k3s miner-pause-broker")
      else if (root.controllable)
        lines.push(root.stopConfirm
          ? "click again to stop — stopping a model server needs confirmation"
          : "checkbox: stop (asks again) / start")
      return lines.join("\n")
    }
  }
}
