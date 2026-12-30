pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// ONE row per configured Strata inference host (poll.py's `strata` section),
// the same one-line contract as AiRow: state pill · host · async checkbox.
//
// Status is the poller's direct HTTP probe of the host's own /v1/models — the
// served model, owner, and context are DATA, never config labels. A host
// answering with something other than the configured expectation stays `up`
// but reads as an anomaly (urgent border, detail line): a wrong server is not
// an outage. Down hosts are unreachable, key-rejected, or misconfigured.
//
// The checkbox shows the LIVE state — an endpoint either serves or it does
// not; there is no desired/live split behind it. Unchecking (a stop) asks for
// one more click first; checking (a start) runs the host's serve script over
// ssh through WMI, so the server survives the disconnect. Both go through
// strata-control and settle on the next poll — never optimistically.
Item {
  id: root

  required property var strata

  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  readonly property color accent: Commons.Color.accent
  property string fontFamily: Style.font.family
  property bool busy: false
  // What the in-flight action is ("Starting…"), so the row can say it.
  property string pendingText: ""

  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property bool up: !!root.strata && String(root.strata.state || "") === "up"
  readonly property bool controllable: !!root.strata && root.strata.controllable !== false
  // Serving, but not as configured (a model/context mismatch, or a degraded
  // answer): an anomaly, flagged like a should-run row that is not running.
  readonly property bool mismatched: root.up && String(root.strata.error || "") !== ""
  readonly property bool flagged: !root.up || root.mismatched

  readonly property color stateColor: root.up ? root.accent : root.urgent
  readonly property string stateLabel: root.up ? (root.mismatched ? "mismatch" : "serving") : "down"

  // Detail line for the identity column: what the endpoint actually serves.
  readonly property string detailText: {
    if (!root.strata) return ""
    if (!root.up) return String(root.strata.error || "endpoint not answering")
    var parts = []
    var model = String(root.strata.model || "")
    if (model !== "") parts.push(model)
    var context = root.strata.context
    if (context !== null && context !== undefined) parts.push(Number(context) + " ctx")
    if (parts.length === 0) return String(root.strata.error || "no model listed")
    return parts.join(" · ")
  }

  // Fixed one-slot control lane (no switch chip exists on this row), the same
  // box size as the other row families so the columns line up across sections.
  readonly property int controlBoxSize: Math.max(22, Math.round(Style.spacing.controlHeight * 0.55))

  signal toggleRequested()

  // Stopping is deliberate (the same rule as the miners and the AI rows): the
  // first click ARMS the stop, a second within 5 s commits, an expired arm
  // cancels.
  property bool stopConfirm: false

  function requestToggle() {
    if (root.busy || !root.controllable) return
    if (root.up && !root.stopConfirm) {
      root.stopConfirm = true
      stopConfirmTimer.restart()
      return
    }
    root.stopConfirm = false
    root.toggleRequested()
  }

  Timer {
    id: stopConfirmTimer
    interval: 5000
    repeat: false
    onTriggered: root.stopConfirm = false
  }

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  implicitHeight: headline.implicitHeight + Style.spacing.lg * 2

  BorderSurface {
    anchors.fill: parent
    radius: Style.cornerRadius + Style.space(3)
    // Down and mismatched rows recede rather than disappear: a configured
    // endpoint that is not serving is still a fact about the fleet.
    color: root.alpha(root.foreground, root.up ? 0.045 : 0.022)
    borderSpec: Border.none()
  }

  // ---- State, identity, control -----------------------------------------
  Item {
    id: headline
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    anchors.leftMargin: Style.space(10)
    anchors.rightMargin: Style.space(10)
    implicitHeight: Math.max(statePill.implicitHeight, nameText.implicitHeight,
                             controlsLane.implicitHeight)

    BorderSurface {
      id: statePill
      anchors.left: parent.left
      anchors.verticalCenter: parent.verticalCenter
      // Fixed-width pill, same as the miner and AI rows, so the identity
      // column never shifts when an endpoint drops or recovers.
      implicitWidth: Style.space(58)
      implicitHeight: statePillText.implicitHeight + Style.space(4)
      radius: height / 2
      color: root.alpha(root.stateColor, 0.12)
      borderSpec: root.flagged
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
        font.bold: root.up && !root.mismatched
        textFormat: Text.PlainText
      }
    }

    // The host name IS the fleet entry — the precise, actionable identity.
    // The port, served model, and owner live in the tooltip.
    Text {
      id: nameText
      anchors.left: statePill.right
      anchors.right: root.detailText !== "" ? detailLabel.left : controlsLane.left
      anchors.leftMargin: Style.spacing.md
      anchors.rightMargin: root.detailText !== "" ? Style.spacing.sm : Style.spacing.md
      anchors.verticalCenter: parent.verticalCenter
      text: root.strata ? String(root.strata.host || "") : ""
      color: root.up ? root.foreground : root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      font.bold: true
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Text {
      id: detailLabel
      visible: root.detailText !== ""
      anchors.right: controlsLane.left
      anchors.rightMargin: Style.spacing.md
      anchors.verticalCenter: parent.verticalCenter
      text: root.detailText
      color: root.mismatched || !root.up ? root.urgent : root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Item {
      id: controlsLane
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      width: root.controlBoxSize
      implicitHeight: root.controlBoxSize

      Item {
        id: control
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        visible: root.controllable
        readonly property int boxSize: root.controlBoxSize
        // Live state: an endpoint either serves or it does not. There is no
        // desired/live split — the box shows what the probe found.
        readonly property bool checked: root.up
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
      if (!root.strata) return ""
      var lines = []
      lines.push(String(root.strata.host || "") + "  ·  port " + Number(root.strata.port || 0)
        + "  ·  OpenAI /v1/models")
      if (root.up) {
        var facts = []
        var model = String(root.strata.model || "")
        var owner = String(root.strata.ownedBy || "")
        var context = root.strata.context
        if (model !== "") facts.push(model)
        if (owner !== "") facts.push(owner)
        if (context !== null && context !== undefined) facts.push(Number(context) + " ctx")
        if (facts.length > 0) lines.push("serving " + facts.join(" · "))
        if (root.mismatched) lines.push(String(root.strata.error))
      } else {
        lines.push(String(root.strata.error || "endpoint not answering"))
        if (root.strata.auth === true)
          lines.push("endpoint requires an api key (strata entry: apiKey)")
      }
      // Inference shares the card with mining; the row never implies the GPU
      // is reserved for this endpoint.
      lines.push("mining may share the card — inference and mining coexist")
      if (root.controllable)
        lines.push(root.stopConfirm
          ? "click again to stop — stopping the server needs confirmation"
          : "checkbox: stop (asks again) / start · over ssh")
      return lines.join("\n")
    }
  }
}