pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model
import "util/format.js" as Format

// ONE row per GPU: this card's own readings (temperature, power, VRAM) and
// the miner that drives it (state, hashrate against its model's baseline,
// share throughput), with the async pause/resume checkbox.
//
// The fleet runs one miner per card (the fleet definition enforces the dedup),
// so the old panel's separate "GPUs" and "Miners" lists were two views of the
// same seven cards — that duplication was most of the panel's height. The
// panel now pairs them (Model.matchGpu) and renders this one row.
//
// Fixed geometry: two text lines and a meter whose width does not move, so the
// numbers sit in the same column on every row and every poll. The theme's
// accent marks active state; urgent is spent only on anomalies: a card not
// mining, above its temperature alarm, or under three quarters of its model's
// expected peak. Nominal readings stay quiet.
//
// Every colour comes from the theme. The previous version hardcoded a grey
// surface and green/orange/red status colours, which fought every theme that
// was not dark.
//
// THE ROW SPEC. This file, AiRow.qml and components/WorkloadRow.qml are one
// visual language, and these are its numbers — change one, change all three:
//
//   surface    radius Style.cornerRadius + Style.space(3),
//              alpha(foreground, live ? 0.045 : 0.022), a border only when
//              the row is FLAGGED (heat, unreachable host, unowned hold)
//   inset      Style.space(10) left and right, Style.spacing.lg top and bottom
//   state      one one-word pill, Style.space(58) wide, caption, on the LEFT;
//              accent for active, dim for paused, urgent for down/held
//   identity   bodySmall bold; readings and detail caption, dim
//   rhythm     Style.space(2) between a row's own lines, Style.spacing.md
//              between rows in a section
//
// A row family may differ in what it SHOWS — this one carries a hashrate meter
// and the pause controls, the AI rows a switch chip, the workload rows no
// controls at all — but never in those numbers. Three lists that each picked
// their own padding and their own fill is what made the panel read as three
// different panels stacked in one popup.
Item {
  id: root

  required property var miner
  // The GPU record this miner drives (Model.matchGpu); null when the host
  // reports no such card.
  property var gpu: null
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  readonly property color accent: Commons.Color.accent
  property string fontFamily: Style.font.family
  property int tempWarnC: 70
  property int tempAlarmC: 80
  property bool busy: false
  // Fully formatted by Panel (e.g. "$1.15/day"), empty when unknown — number
  // formatting stays in one place, the same split the poller uses. Shown in
  // the hover detail, not the row lines.
  property string earningsText: ""
  // Who holds the pause (from the broker audit ledger), why, and when the
  // hold started. Empty when the user paused it themselves or it is not
  // paused. Shown inline on the row so a stranded hold is visible at a
  // glance — no expansion, no tooltip needed.
  property string pausedBy: ""
  property string pausedReason: ""
  property string pausedSince: ""
  // Reference to the fleet (Main instance) so the force-release button can
  // call fleet.forceRelease(). Set by the panel when creating each row.
  property var fleet: null
  // Resident AI workload sharing this card (brokerResident), resolved by
  // Panel from the AI rows. Shown inline and in the hover detail.
  property var companion: null

  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property bool online: !!miner && miner.online === true
  // Paused BY THE USER (the k3s Deployment is scaled to 0): a deliberate stop,
  // rendered differently from a failure. Read from the poller's spec-derived
  // flag, never inferred from "not online".
  readonly property bool paused: !!miner && miner.paused === true
  // Its host could not be reached, so this row's state is unknown rather than
  // stopped — offering "Resume" would imply we know it is not running.
  readonly property bool unknown: !!miner && miner.hostReachable === false && !online && !paused
  // Monitor-only rows (the Kryptex app rig) get no pause/resume at all.
  readonly property bool controllable: !root.miner || root.miner.controllable !== false
  // The software chip that used to sit in the control rail is gone: it crowded
  // the hashrate on the win-b row. Nothing was lost by removing it, because
  // peakminer (GPU) and xmrig (CPU) are separate LANES, not alternatives for
  // one card — a slot chooses its own binary (gpu: peakminer | SRB Miner,
  // cpu: xmrig | SRB Miner). That per-slot switch lives on the state pill now:
  // middle-click only, so a stray left click is still inert and the rail keeps
  // its width.
  readonly property bool switchable: !!root.miner && !root.unknown
    && !!root.miner.softwareOptions && root.miner.softwareOptions.length > 1

  // Two pause modes for a broker-managed card with a resident model:
  // HOLD (checkbox) pauses the miner and keeps the resident; the LLM button
  // also scales the resident to 0 when extra RAM/VRAM is needed.
  readonly property bool evictHeld: !!root.miner && root.paused
    && root.miner.brokerHeld === true
    && (String(root.miner.brokerHoldMode || "") === "evict"
        || root.miner.brokerResidentEvicted === true)
  // Independent LLM load/unload control: shown only on a card whose broker
  // entry advertises a resident model lane. Loaded means the resident is not
  // evicted and its companion workload (when known) is not paused.
  readonly property bool hasLlm: !!root.miner
    && String(root.miner.brokerResident || "") !== ""
  readonly property bool llmLoaded: root.hasLlm
    && root.miner.brokerResidentEvicted !== true
    && !(root.companion && root.companion.managed === true
         && root.companion.state === "paused")
  readonly property bool canToggleLlm: !root.unknown && root.controllable
    && root.hasLlm && root.pausedBy === ""
  readonly property string llmName: root.miner
    ? String(root.miner.brokerResident || "resident") : "resident"

  // Fixed two-slot control lane. Both slots are reserved on every row, even
  // when only one is populated, so the meter column and the identity column
  // never shift sideways when a hold appears or clears. This is the HUD rule
  // applied to a panel: geometry is stable, only emphasis changes.
  readonly property int controlBoxSize: Math.max(22, Math.round(Style.spacing.controlHeight * 0.55))
  readonly property int controlLaneWidth: controlBoxSize * 2 + Style.spacing.sm

  // The card's readings resolved once, in one place (Model.rowFacts), so the
  // row and the panel's exception ordering can never disagree about whether
  // this card is an anomaly.
  readonly property var facts: Model.rowFacts(root.miner, root.gpu, root.tempAlarmC)
  readonly property string shortName: facts.shortName
  readonly property real temp: facts.temp
  readonly property real power: facts.power
  readonly property bool tempAlarming: facts.hot
  readonly property bool lowHashrate: facts.low

  // The pill carries ONE word. Who holds a pause and how long it has been held
  // belongs to the detail line; cramming it into a fixed-width pill made the
  // text elide and read as a truncated word rather than a state.
  readonly property string stateLabel: root.paused
    ? "paused"
    : (root.online ? "active" : (root.unknown ? "unknown" : "inactive"))
  // paused is stated (dim), not flagged: the user did it. A card that is not
  // mining and is not paused — or a host we cannot reach — is the failure.
  // A hold opened by another actor (borrow-art, game watch) is NOT a user
  // choice: it uses the urgent colour so a stranded hold stands out.
  readonly property color stateColor: root.online ? root.accent : (root.paused ? (root.pausedBy !== "" ? root.urgent : root.dim) : root.urgent)
  readonly property bool stateFlagged: !root.online && !root.paused

  // The pill already owns the state word. Repeating it in the meter column
  // read as "paused ... paused" in the live panel; an offline row now leaves
  // the numeric column empty, which also keeps the column fixed-width.
  readonly property string rateText: root.online
    ? Format.formatHashrate(facts.hashrate)
    : ""

  // Shares per hour is the throughput signal; when the pool has not accepted a
  // share recently the age of the last one is the useful number instead.
  readonly property string shareText: {
    if (!root.online || !root.miner) return ""
    var rate = Number(root.miner.shareRatePerHour || 0)
    if (rate > 0) return Math.round(rate) + " sh/h"
    var age = Number(root.miner.lastShareAgeSec || 0)
    if (age > 0) return "last share " + root.ageText(age)
    return ""
  }

  function ageText(seconds) {
    var value = Math.max(0, Number(seconds || 0))
    if (value < 90) return Math.round(value) + "s ago"
    if (value < 5400) return Math.round(value / 60) + "m ago"
    return Math.round(value / 3600) + "h ago"
  }

  // The age of the hold, computed from pausedSince (epoch ms). Empty when
  // not held by another actor.
  readonly property string holdAgeText: {
    if (!root.pausedBy || !root.pausedSince) return ""
    var ts = Number(root.pausedSince)
    if (!ts || ts <= 0) return ""
    var ageSec = (Date.now() - ts) / 1000
    return "held " + root.ageText(ageSec)
  }

  // One-line hold detail: who holds it, why, and how long ago. Shown on the
  // second row only when another actor holds the pause.
  readonly property string holdDetailText: {
    if (!root.pausedBy) return ""
    var parts = []
    if (root.pausedReason !== "") parts.push(root.pausedReason)
    if (root.holdAgeText !== "") parts.push(root.holdAgeText)
    return parts.join("  ·  ")
  }

  // One-line mode detail for a user-owned pause: the default HOLD keeps the
  // resident model, the LLM button loads/unloads it independently.
  readonly property string modeDetailText: {
    if (!root.miner || !root.paused) return ""
    if (root.evictHeld) return "resident evicted"
    if (root.miner.brokerHeld === true && String(root.miner.brokerResident || "") !== "")
      return "hold · resident kept"
    return ""
  }

  // One-line co-tenant summary (e.g. "vLLM C · 1 req"): profile +
  // live request count from the AI row on this card. Empty when none.
  readonly property string companionText: {
    if (!root.companion) return ""
    var c = root.companion
    var p = c.probe || ({})
    var name = String(c.label || c.id || "")
    var cut = name.indexOf(" · ")
    if (cut > 0) name = name.slice(0, cut)
    var prof = String(c.profile || "")
    var head = name + (prof !== "" ? " " + prof : "")
    var activity = ""
    if (String(c.state || "") === "paused") activity = "paused"
    else if (p.health === true) {
      var run = Number(p.requestsRunning || 0)
      var wait = Number(p.requestsWaiting || 0)
      activity = run > 0 ? run + " req" : "idle"
      if (wait > 0) activity += " · " + wait + " queued"
    } else if (p.health === false) {
      activity = "probe down"
    }
    return activity !== "" ? head + " · " + activity : head
  }

  function compactCount(value) {
    var n = Number(value || 0)
    if (n >= 1e9) return (n / 1e9).toFixed(1).replace(/\.0$/, "") + "B"
    if (n >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M"
    if (n >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "k"
    return String(Math.round(n))
  }

  // Hover details for the resident workload: profile/mode, live model,
  // running/waiting requests, KV pressure, cache hit rate, token totals.
  readonly property string companionTooltip: {
    if (!root.companion) return ""
    var c = root.companion
    var p = c.probe || ({})
    var bits = []
    if (String(c.profile || "") !== "")
      bits.push("profile " + c.profile
        + (String(c.servingMode || "") !== "" ? " (" + c.servingMode + ")" : ""))
    if (String(c.state || "") === "paused") bits.push("paused")
    else if (p.health === false) bits.push("probe down")
    var modelId = String(c.model || p.model || "")
    if (modelId === "" && p.models && p.models.length > 0)
      modelId = String(p.models[0].id || "")
    if (modelId !== "") bits.push("model " + modelId)
    if (p.health === true) {
      bits.push(Number(p.requestsRunning || 0) + " running")
      if (Number(p.requestsWaiting || 0) > 0) bits.push(Number(p.requestsWaiting) + " waiting")
      if (Number(p.kvCacheUsage || 0) > 0) bits.push("KV " + Math.round(Number(p.kvCacheUsage) * 100) + "%")
      if (Number(p.prefixCacheHitRate || 0) > 0)
        bits.push("cache " + Math.round(Number(p.prefixCacheHitRate) * 100) + "%")
      if (Number(p.tokensInTotal || 0) > 0 || Number(p.tokensOutTotal || 0) > 0)
        bits.push("tok " + root.compactCount(p.tokensInTotal) + " in / "
          + root.compactCount(p.tokensOutTotal) + " out")
    }
    var line = "resident " + String(c.label || c.id || "")
    if (bits.length > 0) line += "  ·  " + bits.join("  ·  ")
    return line
  }

  signal toggleRequested()
  signal llmLoadRequested()
  signal llmUnloadRequested()

  // Stopping a miner is deliberate: the first click ARMS this row (the box
  // turns urgent and shows "!"), a second click within 5 s commits, and the
  // arm expiring cancels. Resuming needs a single click. Nothing in this
  // panel can stop a miner without the explicit click-plus-confirm pair.
  property bool stopConfirm: false
  property bool llmConfirm: false

  function wouldStop() {
    if (!root.miner) return false
    return root.miner.managed ? !root.miner.paused : root.online
  }

  function requestToggle() {
    if (root.busy) return
    if (root.wouldStop() && !root.stopConfirm) {
      root.stopConfirm = true
      stopConfirmTimer.restart()
      return
    }
    root.stopConfirm = false
    root.toggleRequested()
  }

  function requestLlmToggle() {
    if (root.busy || !root.canToggleLlm) return
    if (root.llmLoaded && !root.llmConfirm) {
      root.llmConfirm = true
      llmConfirmTimer.restart()
      return
    }
    root.llmConfirm = false
    if (root.llmLoaded) root.llmUnloadRequested()
    else root.llmLoadRequested()
  }

  Timer {
    id: stopConfirmTimer
    interval: 5000
    repeat: false
    onTriggered: root.stopConfirm = false
  }

  Timer {
    id: llmConfirmTimer
    interval: 5000
    repeat: false
    onTriggered: root.llmConfirm = false
  }

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  implicitHeight: layout.implicitHeight + Style.spacing.lg * 2

  BorderSurface {
    anchors.fill: parent
    radius: Style.cornerRadius + Style.space(3)
    // Offline rows recede rather than disappear: a stopped miner is still a
    // fact about the fleet.
    color: root.alpha(root.foreground, root.online ? 0.045 : 0.022)
    // Heat and a hold owned by another actor are the two states that ask for
    // a decision. Everything else stays quiet, including a user's own pause.
    borderSpec: root.tempAlarming || (root.pausedBy !== "" && !root.online)
      ? Border.flat(root.alpha(root.urgent, 0.32), 1)
      : Border.none()
  }

  Column {
    id: layout
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    anchors.leftMargin: Style.space(10)
    anchors.rightMargin: Style.space(10)
    // The row spec's rhythm: the readings sit under the headline at the same
    // 2 px the other row families use for their second line.
    spacing: Style.space(2)

    // ---- State, identity, hashrate against baseline, control ----------
    Item {
      id: headline
      width: parent.width
      implicitHeight: Math.max(statePill.implicitHeight, nameText.implicitHeight, rate.implicitHeight, control.implicitHeight)

      BorderSurface {
        id: statePill
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        // Fixed width, one size for every state word: the rows' identity
        // column must not shift sideways when a miner pauses or drops.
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
          text: root.stateLabel
          color: root.stateColor
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: root.online
          textFormat: Text.PlainText
        }

        // The per-slot software switch, off the crowded rail (see switchable).
        // It cycles THIS slot's binaries, so the GPU row never offers a CPU
        // miner and vice versa.
        MouseArea {
          anchors.fill: parent
          hoverEnabled: true
          acceptedButtons: Qt.MiddleButton
          cursorShape: root.switchable ? Qt.PointingHandCursor : Qt.ArrowCursor
          onClicked: if (root.switchable && root.fleet) root.fleet.switchSoftware(root.miner)
        }
      }

      // Host and card, one line, elided from the right: the card model is the
      // part worth keeping when the panel is narrow.
      Text {
        id: nameText
        anchors.left: statePill.right
        anchors.right: rate.left
        anchors.rightMargin: Style.spacing.md
        anchors.verticalCenter: parent.verticalCenter
        text: root.miner ? String(root.miner.host || "") + "  " + root.shortName : ""
        color: root.online ? root.foreground : root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        font.bold: true
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }

      // Right rail: two reserved control slots. The checkbox is the desired
      // state; the force-release slot appears only for a hold owned by another
      // actor. Reserving BOTH slots keeps the meter column fixed — the old
      // geometry let the release icon land on top of the hashrate text.
      // The control is an async CHECKBOX, not a verb button: it shows the
      // miner's DESIRED state (a k3s miner: its Deployment spec — checked
      // means "should be running", so a transient outage keeps the box
      // checked while the fleet self-heals; unmanaged rows fall back to live
      // state). Flipping it OFF (a stop) asks for one more click first —
      // stopConfirm arms the box, and only the confirmed flip reaches
      // miner-control. A flip requests pause/resume through the one
      // in-flight action path; `busy` shows a pending mark and swallows
      // further flips, and the box settles when the next poll lands — never
      // optimistically.
      Item {
        id: controlLane
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        width: root.controlLaneWidth
        implicitHeight: root.controlBoxSize

        Item {
          id: control
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          // No control at all while the host is out of contact: the action
          // would travel the same connection the poll just failed to make.
          visible: !root.unknown && root.controllable
          readonly property bool checked: !!root.miner
            && (root.miner.managed ? !root.miner.paused : root.online)
          width: root.controlBoxSize
          height: root.controlBoxSize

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

        // Force-release: the second slot, used only when another actor holds
        // the miner. It lives in the same rail as the checkbox, never over
        // the meter, and its slot stays reserved when it is hidden.
        Item {
          id: forceRelease
          anchors.left: parent.left
          anchors.verticalCenter: parent.verticalCenter
          visible: !root.unknown && root.controllable && root.pausedBy !== ""
          width: root.controlBoxSize
          height: root.controlBoxSize

          BorderSurface {
            id: forceBox
            anchors.fill: parent
            radius: Style.cornerRadius + Style.space(2)
            color: root.alpha(root.urgent, forceMouse.containsMouse ? 0.24 : 0.14)
            borderSpec: Border.flat(root.alpha(root.urgent, 0.55), 1)
            opacity: root.busy ? 0.55 : 1

            Behavior on color { ColorAnimation { duration: Style.duration(120) } }

            Text {
              anchors.centerIn: parent
              text: "\u{F0E47}"
              color: root.urgent
              font.family: root.fontFamily
              font.pixelSize: Style.font.bodySmall
              textFormat: Text.PlainText
            }
          }

          MouseArea {
            id: forceMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: if (root.fleet) root.fleet.forceRelease(root.miner)
            PanelToolTip {
              visible: forceMouse.containsMouse
              fontFamily: root.fontFamily
              text: "Force-release hold by " + root.pausedBy
              + (root.pausedReason !== "" ? " · " + root.pausedReason : "")
              + (root.pausedSince !== "" ? " · held " + root.ageText((Date.now() - Number(root.pausedSince || 0)) / 1000) : "")
            }
          }
        }

        // LLM load/unload: the second slot works the card's resident model on
        // its own through the broker's resident-only path. The checkbox stays
        // the miner's pause/resume; this control appears only when the broker
        // reports a resident lane for this GPU.
        Item {
          id: llmControl
          anchors.left: parent.left
          anchors.verticalCenter: parent.verticalCenter
          visible: root.canToggleLlm
          width: root.controlBoxSize
          height: root.controlBoxSize

          BorderSurface {
            id: llmBox
            anchors.fill: parent
            radius: Style.cornerRadius + Style.space(2)
            color: root.llmLoaded
              ? root.alpha(root.accent, llmMouse.containsMouse ? 0.28 : 0.20)
              : root.alpha(root.foreground, llmMouse.containsMouse ? 0.10 : 0.035)
            borderSpec: root.llmConfirm
              ? Border.flat(root.alpha(root.urgent, 0.75), 1)
              : root.llmLoaded
                ? Border.flat(root.alpha(root.accent, 0.62), 1)
                : Border.flat(root.alpha(root.foreground, 0.22), 1)
            opacity: root.busy ? 0.55 : 1

            Behavior on color { ColorAnimation { duration: Style.duration(120) } }

            Text {
              anchors.centerIn: parent
              text: root.busy ? "…" : (root.llmConfirm ? "!" : "LLM")
              color: root.busy ? root.dim
                : (root.llmConfirm ? root.urgent
                  : (root.llmLoaded ? root.foreground : root.alpha(root.foreground, 0.62)))
              font.family: root.fontFamily
              font.pixelSize: Math.max(8, Math.round(Style.font.caption * 0.9))
              font.bold: true
              textFormat: Text.PlainText
            }
          }

          MouseArea {
            id: llmMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: root.requestLlmToggle()
            PanelToolTip {
              visible: llmMouse.containsMouse
              fontFamily: root.fontFamily
              text: root.llmConfirm
                ? "Click again to unload — " + root.llmName
                : (root.llmLoaded
                    ? "LLM loaded — " + root.llmName + " · click to unload"
                    : "LLM unloaded — click to load " + root.llmName)
            }
          }
        }
      }

      // The meter column is fixed width so bars line up down the list: bar =
      // hashrate against the model's expected peak (Model.js), number beside
      // it. It anchors to the control rail, not to whichever button happens
      // to be visible, so a hold can never paint over the number.
      Item {
        id: rate
        // Straight to the control rail. The software chip that used to sit
        // between them is gone (it crowded the hashrate text on the win-b
        // row for a fact the tooltip already carries).
        anchors.right: controlLane.left
        anchors.rightMargin: Style.spacing.md
        anchors.verticalCenter: parent.verticalCenter
        implicitWidth: Style.space(134)
        implicitHeight: Math.max(track.height, rateValue.implicitHeight)

        Rectangle {
          id: track
          anchors.left: parent.left
          anchors.verticalCenter: parent.verticalCenter
          width: Math.round(parent.width * 0.44)
          height: Math.max(Style.space(4), Math.round(Style.spacing.controlHeight * 0.14))
          radius: height / 2
          color: root.alpha(root.foreground, 0.12)
        }

        Rectangle {
          anchors.left: track.left
          anchors.verticalCenter: track.verticalCenter
          height: track.height
          radius: track.radius
          // No baseline for the model (or no reading) -> an empty track, never
          // a full one: a full bar would read as "at expected".
          width: track.width * Math.max(0, root.facts.ratio)
          color: root.lowHashrate ? root.urgent : root.accent

          Behavior on width {
            NumberAnimation { duration: 160; easing.type: Easing.OutCubic }
          }
        }

        Text {
          id: rateValue
          anchors.right: parent.right
          anchors.left: track.right
          anchors.leftMargin: Style.spacing.sm
          anchors.verticalCenter: parent.verticalCenter
          horizontalAlignment: Text.AlignRight
          text: root.rateText
          color: root.lowHashrate ? root.urgent : (root.online ? root.foreground : root.dim)
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          font.bold: true
          elide: Text.ElideRight
          textFormat: Text.PlainText
        }
      }
    }

    // ---- The readings that only appear when they mean something -------
    // Temperature (urgent only at/above the alarm threshold), power, share
    // throughput, and the row's one extra fact when it has one.
    Item {
      width: parent.width
      implicitHeight: Math.max(tempText.implicitHeight, rest.implicitHeight)

      Text {
        id: tempText
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        // The temperature is the one reading worth the signal colour on its
        // own: heat is what kills a mining card.
        text: {
          if (!root.online) return ""
          if (root.temp <= 0) return "temp —"
          return root.temp.toFixed(0) + "°C"
        }
        color: root.tempAlarming ? root.urgent : root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: root.tempAlarming
        textFormat: Text.PlainText
      }

      Text {
        id: rest
        anchors.left: tempText.right
        anchors.right: parent.right
        anchors.leftMargin: tempText.text !== "" ? Style.spacing.sm : 0
        anchors.verticalCenter: parent.verticalCenter
        elide: Text.ElideRight
        text: {
          if (!root.online) {
            var parts = []
            if (root.holdDetailText !== "") parts.push(root.holdDetailText)
            if (root.modeDetailText !== "") parts.push(root.modeDetailText)
            if (root.companionText !== "") parts.push(root.companionText)
            return parts.join("  ·  ")
          }
          var parts = []
          if (root.power > 0) parts.push(Format.formatPower(root.power))
          if (root.companionText !== "") parts.push(root.companionText)
          if (root.shareText !== "") parts.push(root.shareText)
          // The collector's SRB window ratio: the miner is running at less
          // than half its own sustained rate (the gaming-rig signal). The
          // word is the marker; the tooltip carries the numbers.
          if (root.miner && root.miner.throttled === true) parts.push("throttled")
          // baselineText() already ends in "TH/s expected"; adding another
          // prefix produced the live "expected 95-98 TH/s expected" echo.
          var pressure = Model.baselineText(root.miner)
          if (pressure !== "" && root.lowHashrate) parts.push(pressure)
          return parts.join("  ·  ")
        }
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        textFormat: Text.PlainText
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
      if (!root.miner) return ""
      var lines = []
      var target = String(root.miner.unit || (root.miner.k8s && root.miner.k8s.deploy) || "")
      lines.push(String(root.miner.host) + " · " + target
        + (root.gpu && root.gpu.index !== undefined ? "  ·  GPU " + String(root.gpu.index) : "")
        + "  ·  port " + String(root.miner.port))
      lines.push(root.online
        ? root.miner.hashrateText + " · " + Format.formatPower(root.power) + " · " + root.temp.toFixed(0) + "°C"
        : root.stateLabel + (root.paused
            ? (root.miner.brokerHeld === true ? " (broker hold)" : " (deployment scaled to 0)")
            : ""))
      if (root.pausedBy === "" && root.miner.brokerHeld === true && root.companionText !== "")
        lines.push("co-mining: " + root.companionText)
      if (root.evictHeld)
        lines.push("eviction mode: miner paused and resident evicted (extra RAM free)")
      else if (root.pausedBy === "" && root.miner.brokerHeld === true
               && String(root.miner.brokerResident || "") !== "")
        lines.push("hold mode: miner paused, resident kept")
      // Hold detail from the broker audit ledger: who holds the pause, why,
      // and since when. Only meaningful when another actor holds it.
      if (root.pausedBy !== "") {
        var holdLine = "hold by " + root.pausedBy
        if (root.pausedReason !== "") holdLine += " · " + root.pausedReason
        if (root.pausedSince !== "") {
          var ts = Number(root.pausedSince)
          if (ts && ts > 0) {
            var ageSec = (Date.now() - ts) / 1000
            holdLine += " · held " + root.ageText(ageSec)
          }
        }
        lines.push(holdLine)
      }
      // Collector facts, when the Windows host's payload carries them: who is
      // on the box, and the SRB window ratio that flags a throttled miner.
      if (String(root.miner.sessionText || "") !== "")
        lines.push("user session: " + String(root.miner.sessionText))
      if (root.miner.throttled === true) {
        var windows = root.miner.srbWindows || ({})
        var sustained = Number(windows["1hr"] || windows["6hr"] || 0)
        lines.push("throttled: 1min " + Format.formatHashrate(Number(windows["1min"] || 0))
          + " vs " + Format.formatHashrate(sustained) + " sustained")
      }
      if (root.gpu) {
        var vram = root.gpu.vramTotal > 0
          ? Format.formatMiB(root.gpu.vramUsed || 0) + " / " + Format.formatMiB(root.gpu.vramTotal)
          : ""
        var used = [String(root.gpu.utilText || ""), vram, String(root.gpu.fanText || "") !== "—" ? "fan " + root.gpu.fanText : ""]
          .filter(function(part) { return part !== "" })
          .join("  ·  ")
        if (used !== "") lines.push(used)
        if (root.gpu.owner) lines.push("on card: " + String(root.gpu.owner))
      }
      if (root.companionTooltip !== "") lines.push(root.companionTooltip)
      var expected = Model.baselineText(root.miner)
      if (expected !== "" && root.online) lines.push(expected)
      if (root.gpu && root.gpu.note) lines.push(String(root.gpu.note))
      if (root.online && root.shareText !== "") lines.push(root.shareText + " accepted")
      // Stated, not implied: the two Windows rigs are polled over ssh, where
      // nothing reports share throughput.
      if (root.online && root.shareText === "") lines.push("no share data for this host")
      if (root.online && root.earningsText !== "") lines.push(root.earningsText + " at the current pool rate")
      if (root.online && Number(root.miner.xmrigHashrate || 0) > 0)
        lines.push("XMR " + root.miner.xmrigText + " · " + Number(root.miner.xmrigShares || 0).toFixed(0)
          + " shares of " + Number(root.miner.xmrigSharesTotal || 0).toFixed(0)
          + (root.miner.xmrigPool ? " · " + root.miner.xmrigPool : ""))
      // The row no longer shows which software is running or the XMR lane:
      // both crowded the hashrate. There is no switch behind them either —
      // peakminer drives the GPU lane and xmrig the CPU lane, they are not
      // alternatives for one card — so the software stays a hover fact.
      if (String(root.miner.software || "") !== "")
        lines.push("software: " + String(root.miner.software)
          + (root.switchable
            ? "  ·  middle-click the state to switch this slot ("
              + root.miner.softwareOptions.map(function(o) { return String(o.displayName || o.key) }).join(" / ") + ")"
            : ""))
      if (root.controllable && !root.unknown) {
        lines.push(root.stopConfirm
          ? "click again to pause — stopping a miner needs confirmation"
          : "checkbox: hold — pause miner, keep resident / resume")
        if (root.canToggleLlm)
          lines.push(root.llmLoaded
            ? "LLM button: unload " + root.llmName + " (miner keeps its own state)"
            : "LLM button: load " + root.llmName + " (miner keeps its own state)")
      }
      return lines.join("\n")
    }
  }
}
