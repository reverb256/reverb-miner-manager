pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "../Model.js" as Model
import "../util/format.js" as Format

// One inference lane chip with two layouts:
//   wide    — full-width activity row for busy lanes: identity and state on the
//             left, decode/prefill/request rates in the middle, seat pips on
//             the right, and a load spine along the left edge.
//   compact — narrow chip for idle/down lanes: identity and state header, a
//             short activity line, seat pips when known, and a slim load bar.
// "auto" picks the wide layout when the chip is at least 300 px wide. Colour
// is never the only cue: the state word carries the state and the dot/tone
// reinforces it. The lane object is the inference row from Model.laneRows.
Item {
  id: root

  property var lane: null
  property string layout: "auto"
  // Interactive chips (the panel's Lanes section) are clickable: the panel
  // opens a drill-down card below the grid, and the selected chip keeps a
  // visible accent edge so the card and the chip read as one selection.
  property bool interactive: false
  property bool selected: false
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family
  signal clicked()

  readonly property bool wide: root.layout === "wide"
    || (root.layout !== "compact" && root.width >= Style.space(300))
  readonly property color dim: Qt.darker(root.foreground, 1.55)
  readonly property color accent: Commons.Color.accent
  readonly property string toneKey: root.lane ? String(root.lane.tone || "muted") : "muted"
  readonly property color toneColor: root.toneKey === "accent" ? root.accent
    : (root.toneKey === "urgent" ? root.urgent : root.dim)
  readonly property string stateKey: root.lane ? String(root.lane.state || "") : ""
  readonly property bool down: root.stateKey === "down" || root.stateKey === "offline"
  readonly property bool live: root.lane ? (root.lane.active === true && !root.down) : false
  readonly property string kindLabel: root.lane ? String(root.lane.kindLabel || "LANE") : "LANE"
  readonly property string laneName: root.lane ? String(root.lane.name || root.lane.id || "") : ""
  readonly property string stateLabel: root.lane ? String(root.lane.stateLabel || root.lane.state || "unknown") : ""
  readonly property string detailText: root.lane ? String(root.lane.detailText || "") : ""
  readonly property string tipText: root.lane ? String(root.lane.tooltip || "") : ""
  readonly property real load: root.lane ? Model.laneLoad(root.lane) : 0
  readonly property bool liveMotion: Style.duration(1) > 0

  readonly property var act: root.lane && root.lane.activity && typeof root.lane.activity === "object"
    ? root.lane.activity : ({})
  readonly property int seatCount: root.lane
    ? Math.max(0, Math.min(12, Number(root.lane.concurrency || 0))) : 0
  readonly property int inFlight: Math.max(0, Number(root.act.inFlight || 0))
  readonly property real tokS: root.down ? 0 : Number(root.act.tokS || 0)
  readonly property real prefillTokS: root.down ? 0 : Number(root.act.prefillTokS || 0)
  readonly property real reqPerMin: root.down ? 0 : Number(root.act.reqPerMin || 0)
  readonly property real errPerMin: root.down ? 0 : Number(root.act.errPerMin || 0)

  readonly property string metaText: {
    if (!root.lane) return ""
    var bits = []
    if (String(root.lane.host || "") !== "") bits.push(String(root.lane.host))
    if (String(root.lane.tier || "") !== "") bits.push("tier " + String(root.lane.tier))
    var models = Array.isArray(root.lane.models) ? root.lane.models : []
    if (models.length === 1) bits.push(String(models[0]))
    else if (models.length > 1) bits.push(models.length + " models")
    return bits.slice(0, 3).join("  ·  ")
  }

  readonly property string activityValue: {
    if (!root.lane) return "—"
    if (root.down) {
      if (root.detailText !== "") return root.detailText
      return root.stateLabel
    }
    if (root.tokS > 0) return Format.formatRate(root.tokS) + " tok/s"
    if (root.prefillTokS > 0) return "prefill " + Format.formatRate(root.prefillTokS)
    if (root.stateKey === "active") return "active"
    if (root.stateKey === "idle") return "0 tok/s"
    if (root.detailText !== "") return root.detailText
    if (root.lane.available === false) return "unavailable"
    return root.stateLabel
  }

  readonly property color activityColor: {
    if (root.down) return root.urgent
    if (root.tokS > 0 || root.prefillTokS > 0 || root.live) return root.accent
    if (root.toneKey === "urgent") return root.urgent
    return root.dim
  }

  readonly property string activitySub: {
    if (!root.lane) return ""
    if (root.down) return ""
    // Non-breaking spaces keep a value with its unit, and the separator with the
    // part before it, when the sub line wraps in a narrow column.
    var parts = []
    if (root.tokS > 0 && root.prefillTokS > 0)
      parts.push("prefill\u00a0" + Format.formatRate(root.prefillTokS))
    if (root.reqPerMin > 0) parts.push(Format.formatRate(root.reqPerMin) + "\u00a0req/\u2060min")
    if (root.errPerMin > 0) parts.push(Format.formatRate(root.errPerMin) + "\u00a0err/\u2060min")
    if (root.inFlight > 0 && root.seatCount <= 0) parts.push(root.inFlight + "\u00a0in\u00a0flight")
    if (parts.length > 0) return parts.join("\u00a0· ")
    var detail = root.detailText
    if (detail !== "" && detail !== root.activityValue) return detail
    if (root.stateKey === "idle") return "ready"
    if (root.lane.available === false) return "unavailable"
    return ""
  }

  readonly property color activitySubColor: root.errPerMin > 0 ? root.urgent : root.dim

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  implicitHeight: root.wide
    ? wideLayout.implicitHeight + Style.space(20)
    : compactLayout.implicitHeight + Style.space(16)

  BorderSurface {
    anchors.fill: parent
    radius: Style.cornerRadius + Style.space(2)
    color: root.alpha(root.selected ? root.accent : root.foreground,
      root.selected ? 0.07 : (root.live ? 0.045 : 0.022))
    borderSpec: root.selected
      ? Border.flat(root.alpha(root.accent, 0.55), 1)
      : (root.toneKey === "urgent"
        ? Border.flat(root.alpha(root.urgent, 0.28), 1)
        : Border.none())
    Behavior on color { ColorAnimation { duration: Style.duration(120) } }
  }

  // Wide layout spine: full height is one lane; the fill is in-flight seats
  // over concurrency, so a busy inference lane reads as a filled column.
  Rectangle {
    id: wideSpineTrack
    visible: root.wide
    anchors.left: parent.left
    anchors.leftMargin: Style.space(6)
    anchors.top: parent.top
    anchors.topMargin: Style.space(8)
    anchors.bottom: parent.bottom
    anchors.bottomMargin: Style.space(8)
    width: Style.space(3)
    radius: width / 2
    color: root.alpha(root.foreground, 0.07)

    Rectangle {
      // Render-thread fill: scaleY from the bottom edge, no height relayout.
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.bottom: parent.bottom
      height: parent.height
      radius: width / 2
      transformOrigin: Item.Bottom
      scale: root.load > 0 ? Math.max(0.02, Math.min(1, root.load)) : 0
      visible: root.load > 0
      color: root.toneColor
      Behavior on scale { NumberAnimation { duration: Style.duration(120); easing.type: Easing.OutCubic } }
    }
  }

  // ---- Wide layout: full-width activity row --------------------------------
  Item {
    id: wideLayout
    visible: root.wide
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    anchors.leftMargin: Style.space(17)
    anchors.rightMargin: Style.space(10)
    implicitHeight: wideBody.implicitHeight
    height: implicitHeight

    readonly property real seatsWidth: root.seatCount > 0 ? Style.space(78) : 0
    readonly property real activityWidth: Math.min(Style.space(190), Math.max(Style.space(92), root.width * 0.40))

    Item {
      id: wideBody
      anchors.left: parent.left
      anchors.right: parent.right
      implicitHeight: Math.max(wideIdentity.implicitHeight, wideActivity.implicitHeight, wideSeats.implicitHeight)
      height: implicitHeight

      Column {
        id: wideIdentity
        anchors.left: parent.left
        anchors.right: wideActivity.left
        anchors.rightMargin: Style.space(10)
        anchors.verticalCenter: parent.verticalCenter
        spacing: Style.space(2)

        Item {
          width: parent.width
          implicitHeight: Math.max(wideDot.height, wideKindTag.implicitHeight, wideNameText.implicitHeight)

          Item {
            id: wideDot
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            width: Style.space(7)
            height: width

            Rectangle {
              anchors.centerIn: parent
              width: parent.width
              height: width
              radius: width / 2
              color: root.alpha(root.toneColor, 0.28)
              visible: root.live && root.liveMotion
              SequentialAnimation on scale {
                running: root.live && root.visible && root.liveMotion
                loops: Animation.Infinite
                NumberAnimation { from: 0.65; to: 1.7; duration: Style.duration(1400); easing.type: Easing.OutCubic }
                NumberAnimation { from: 1.7; to: 0.65; duration: Style.duration(1) }
              }
              SequentialAnimation on opacity {
                running: root.live && root.visible && root.liveMotion
                loops: Animation.Infinite
                NumberAnimation { from: 0.65; to: 0.0; duration: Style.duration(1400); easing.type: Easing.OutCubic }
              }
            }

            Rectangle {
              anchors.centerIn: parent
              width: Style.space(5)
              height: width
              radius: width / 2
              color: root.toneColor
              Behavior on color { ColorAnimation { duration: Style.duration(160) } }
            }
          }

          Text {
            id: wideKindTag
            anchors.left: wideDot.right
            anchors.leftMargin: Style.space(4)
            anchors.verticalCenter: parent.verticalCenter
            text: root.kindLabel
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Math.max(8, Math.round(Style.font.caption * 0.82))
            font.bold: true
            font.letterSpacing: 1.0
            textFormat: Text.PlainText
          }

          Text {
            id: wideNameText
            anchors.left: wideKindTag.right
            anchors.leftMargin: Style.space(5)
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: root.laneName
            color: root.toneKey === "accent" ? root.foreground : root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
            elide: Text.ElideRight
            textFormat: Text.PlainText
          }
        }

        Item {
          width: parent.width
          implicitHeight: Math.max(wideState.implicitHeight, wideMeta.implicitHeight)

          Text {
            id: wideState
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: root.stateLabel
            color: root.toneColor
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
            textFormat: Text.PlainText
          }

          Text {
            id: wideMeta
            visible: root.metaText !== ""
            anchors.left: wideState.right
            anchors.leftMargin: Style.space(6)
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: root.metaText
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            elide: Text.ElideRight
            textFormat: Text.PlainText
          }
        }
      }

      Column {
        id: wideActivity
        anchors.right: wideSeats.left
        anchors.rightMargin: root.seatCount > 0 ? Style.space(10) : 0
        anchors.verticalCenter: parent.verticalCenter
        width: wideLayout.activityWidth
        spacing: Style.space(1)

        Text {
          // The state word already sits in the identity column; hide the
          // primary line when it would only repeat that word.
          visible: root.activityValue !== "" && root.activityValue !== root.stateLabel
          width: parent.width
          horizontalAlignment: Text.AlignRight
          text: root.activityValue
          color: root.activityColor
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          font.bold: true
          elide: Text.ElideRight
          textFormat: Text.PlainText
        }

        Text {
          visible: root.activitySub !== ""
          width: parent.width
          horizontalAlignment: Text.AlignRight
          text: root.activitySub
          color: root.activitySubColor
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          wrapMode: Text.WordWrap
          maximumLineCount: 2
          elide: Text.ElideRight
          textFormat: Text.PlainText
        }
      }

      Column {
        id: wideSeats
        visible: root.seatCount > 0
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        width: wideLayout.seatsWidth
        spacing: Style.space(4)

        Row {
          id: wideSeatsRow
          anchors.left: parent.left
          anchors.right: parent.right
          spacing: Style.space(3)
          readonly property real pipWidth: root.seatCount > 0
            ? Math.max(2, (width - spacing * (root.seatCount - 1)) / root.seatCount) : 0

          Repeater {
            model: root.seatCount

            Rectangle {
              required property int index

              width: wideSeatsRow.pipWidth
              height: Style.space(4)
              radius: height / 2
              color: index < root.inFlight
                ? root.alpha(root.toneColor, 0.95)
                : root.alpha(root.foreground, 0.10)
              Behavior on color { ColorAnimation { duration: Style.duration(120) } }
            }
          }
        }

        Text {
          width: parent.width
          horizontalAlignment: Text.AlignRight
          text: Math.min(root.inFlight, root.seatCount) + "/" + root.seatCount + " seats"
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Math.max(8, Math.round(Style.font.caption * 0.86))
          textFormat: Text.PlainText
        }
      }
    }
  }

  // ---- Compact layout: narrow chip -----------------------------------------
  Column {
    id: compactLayout
    visible: !root.wide
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    anchors.leftMargin: Style.space(8)
    anchors.rightMargin: Style.space(8)
    spacing: Style.space(2)

    Item {
      width: parent.width
      implicitHeight: Math.max(dotWrap.height, kindTag.implicitHeight, stateText.implicitHeight, laneNameText.implicitHeight)

      Item {
        id: dotWrap
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        width: Style.space(7)
        height: width

        Rectangle {
          id: pulseRing
          anchors.centerIn: parent
          width: parent.width
          height: width
          radius: width / 2
          color: root.alpha(root.toneColor, 0.28)
          visible: root.live && root.liveMotion
          SequentialAnimation on scale {
            running: root.live && root.visible && root.liveMotion
            loops: Animation.Infinite
            NumberAnimation { from: 0.65; to: 1.7; duration: Style.duration(1400); easing.type: Easing.OutCubic }
            NumberAnimation { from: 1.7; to: 0.65; duration: Style.duration(1) }
          }
          SequentialAnimation on opacity {
            running: root.live && root.visible && root.liveMotion
            loops: Animation.Infinite
            NumberAnimation { from: 0.65; to: 0.0; duration: Style.duration(1400); easing.type: Easing.OutCubic }
          }
        }

        Rectangle {
          id: statusDot
          anchors.centerIn: parent
          width: Style.space(5)
          height: width
          radius: width / 2
          color: root.toneColor
          Behavior on color { ColorAnimation { duration: Style.duration(160) } }
        }
      }

      Text {
        id: kindTag
        anchors.left: dotWrap.right
        anchors.leftMargin: Style.space(4)
        anchors.verticalCenter: parent.verticalCenter
        text: root.kindLabel
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Math.max(8, Math.round(Style.font.caption * 0.82))
        font.bold: true
        font.letterSpacing: 1.0
        textFormat: Text.PlainText
      }

      Text {
        id: stateText
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: root.stateLabel
        color: root.toneColor
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
        textFormat: Text.PlainText
      }

      Text {
        id: laneNameText
        anchors.left: kindTag.right
        anchors.leftMargin: Style.space(5)
        anchors.right: stateText.left
        anchors.rightMargin: Style.space(5)
        anchors.verticalCenter: parent.verticalCenter
        text: root.laneName
        color: root.toneKey === "accent" ? root.foreground : root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }
    }

    Text {
      width: parent.width
      text: root.activityValue
      color: root.activityColor
      font.family: root.fontFamily
      font.pixelSize: Style.font.body
      font.bold: true
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Text {
      visible: root.activitySub !== ""
      width: parent.width
      text: root.activitySub
      color: root.activitySubColor
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Item {
      id: compactSeats
      visible: root.seatCount > 0
      width: parent.width
      implicitHeight: Math.max(compactSeatsRow.height, compactSeatsLabel.implicitHeight)

      Text {
        id: compactSeatsLabel
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        text: Math.min(root.inFlight, root.seatCount) + "/" + root.seatCount + " seats"
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Math.max(8, Math.round(Style.font.caption * 0.86))
        textFormat: Text.PlainText
      }

      Row {
        id: compactSeatsRow
        anchors.left: parent.left
        anchors.right: compactSeatsLabel.left
        anchors.rightMargin: Style.space(6)
        anchors.verticalCenter: parent.verticalCenter
        spacing: Style.space(3)
        readonly property real pipWidth: root.seatCount > 0
          ? Math.max(2, (width - spacing * (root.seatCount - 1)) / root.seatCount) : 0

        Repeater {
          model: root.seatCount

          Rectangle {
            required property int index

            width: compactSeatsRow.pipWidth
            height: Style.space(4)
            radius: height / 2
            color: index < root.inFlight
              ? root.alpha(root.toneColor, 0.95)
              : root.alpha(root.foreground, 0.10)
            Behavior on color { ColorAnimation { duration: Style.duration(120) } }
          }
        }
      }
    }

    // Slim activity meter: the track stays visible so an empty lane reads as
    // idle, not as a missing widget.
    Rectangle {
      width: parent.width
      height: Style.space(2)
      radius: height / 2
      color: root.alpha(root.foreground, 0.07)

      Rectangle {
        // Render-thread fill: scaleX from the left edge (no width relayout).
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        width: parent.width
        radius: height / 2
        transformOrigin: Item.Left
        scale: root.load > 0 ? Math.max(0, Math.min(1, root.load)) : 0
        visible: root.load > 0
        color: root.toneColor
        Behavior on scale { NumberAnimation { duration: Style.duration(120); easing.type: Easing.OutCubic } }
      }
    }
  }

  MouseArea {
    id: hover
    anchors.fill: parent
    hoverEnabled: true
    acceptedButtons: root.interactive ? Qt.LeftButton : Qt.NoButton
    cursorShape: root.interactive ? Qt.PointingHandCursor : Qt.ArrowCursor
    onClicked: root.clicked()
  }

  PanelToolTip {
    visible: hover.containsMouse && root.tipText !== ""
    fontFamily: root.fontFamily
    text: root.tipText
  }
}
