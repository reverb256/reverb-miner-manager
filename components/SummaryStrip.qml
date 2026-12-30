pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// The fleet hero card: the one place that answers "is the fleet fine right
// now" — big total hashrate, the power draw and poll age as quiet stat
// columns, and status chips for miner counts. This is the same hero used by
// DesktopCard.qml; the panel list uses the same glass surface and tones so
// the wallpaper card and the drop-down panel read as one system.
Item {
  id: root

  property string totalText: ""
  property string countsText: ""
  property string powerText: ""
  property string ageText: ""
  property string earningsText: ""
  property bool countsAlarming: false
  property bool ageAlarming: false
  property var chips: []
  property string baselineText: ""
  property bool baselineAlarming: false
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family

  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property color accent: Commons.Color.accent
  readonly property color muted: Commons.Color.muted
  // Compatibility fallback for callers that only pass countsText.
  readonly property var fallbackChips: countsText !== ""
    ? [{ text: countsText, tone: countsAlarming ? "urgent" : "accent" }]
    : []
  readonly property var shownChips: chips && chips.length > 0 ? chips : fallbackChips

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }

  implicitHeight: surface.implicitHeight

  BorderSurface {
    id: surface
    anchors.fill: parent
    radius: Style.cornerRadius + Style.space(6)
    color: root.alpha(root.foreground, 0.045)
    borderSpec: Border.flat(root.alpha(root.foreground, 0.07), 1)
    implicitHeight: heroColumn.implicitHeight + Style.space(22)
  }

  Column {
    id: heroColumn
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.top: parent.top
    anchors.topMargin: Style.space(11)
    anchors.leftMargin: Style.space(13)
    anchors.rightMargin: Style.space(13)
    spacing: Style.space(9)

    Item {
      width: parent.width
      implicitHeight: Math.max(hashColumn.implicitHeight, statsRow.implicitHeight)

      Column {
        id: hashColumn
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        spacing: Style.space(1)

        Text {
          text: root.totalText !== "" ? root.totalText : "—"
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.display
          font.bold: true
          textFormat: Text.PlainText
        }

        Text {
          text: "FLEET HASHRATE"
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
          font.letterSpacing: 1.25
          textFormat: Text.PlainText
        }

        Text {
          visible: root.baselineText !== ""
          width: Math.min(implicitWidth, Math.max(0, root.width - Style.space(214)))
          text: root.baselineText
          color: root.baselineAlarming ? root.urgent : root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
          textFormat: Text.PlainText
        }
      }

      Row {
        id: statsRow
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        spacing: Style.space(16)

        Column {
          width: Style.space(78)
          spacing: Style.space(1)

          Text {
            width: parent.width
            horizontalAlignment: Text.AlignRight
            text: root.powerText !== "" ? root.powerText : "—"
            color: root.powerText !== "" && root.powerText !== "idle" ? root.foreground : root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
            font.bold: true
            elide: Text.ElideRight
            textFormat: Text.PlainText
          }

          Text {
            width: parent.width
            horizontalAlignment: Text.AlignRight
            text: "POWER"
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
            font.letterSpacing: 1.15
            textFormat: Text.PlainText
          }
        }

        Column {
          width: Style.space(78)
          spacing: Style.space(1)

          Text {
            width: parent.width
            horizontalAlignment: Text.AlignRight
            text: root.ageText !== "" ? root.ageText : "—"
            color: root.ageAlarming ? root.urgent : root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
            font.bold: true
            elide: Text.ElideRight
            textFormat: Text.PlainText
          }

          Text {
            width: parent.width
            horizontalAlignment: Text.AlignRight
            text: "POLL"
            color: root.ageAlarming ? root.urgent : root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            font.bold: true
            font.letterSpacing: 1.15
            textFormat: Text.PlainText
          }
        }
      }
    }

    Item {
      width: parent.width
      implicitHeight: Style.space(20)

      Flow {
        id: chipsFlow
        anchors.left: parent.left
        anchors.right: earningsRow.visible ? earningsRow.left : parent.right
        anchors.rightMargin: earningsRow.visible ? Style.space(8) : 0
        anchors.verticalCenter: parent.verticalCenter
        spacing: Style.space(6)

        Repeater {
          model: root.shownChips

          BorderSurface {
            id: chip
            required property var modelData

            readonly property color tone: modelData.tone === "accent"
              ? root.accent
              : (modelData.tone === "paused" ? root.muted : root.urgent)
            readonly property color labelColor: modelData.tone === "paused"
              ? root.dim
              : (modelData.tone === "urgent" ? root.urgent : root.foreground)

            width: chipContent.implicitWidth + Style.space(16)
            height: Style.space(20)
            radius: height / 2
            color: root.alpha(tone, 0.12)
            borderSpec: Border.none()

            Row {
              id: chipContent
              anchors.centerIn: parent
              spacing: Style.space(5)

              Item {
                width: Style.space(5)
                height: Style.space(20)

                Rectangle {
                  anchors.centerIn: parent
                  width: Style.space(5)
                  height: width
                  radius: width / 2
                  color: chip.tone
                }
              }

              Text {
                height: Style.space(20)
                verticalAlignment: Text.AlignVCenter
                text: String(chip.modelData.text || "")
                color: chip.labelColor
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: true
                textFormat: Text.PlainText
              }
            }
          }
        }
      }

      Text {
        visible: root.shownChips.length === 0
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        text: "waiting for first poll"
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        textFormat: Text.PlainText
      }

      Row {
        id: earningsRow
        visible: root.earningsText !== ""
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        spacing: Style.space(6)

        Text {
          height: Style.space(20)
          verticalAlignment: Text.AlignVCenter
          text: "EST. DAY"
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          font.bold: true
          font.letterSpacing: 1.15
          textFormat: Text.PlainText
        }

        Text {
          height: Style.space(20)
          verticalAlignment: Text.AlignVCenter
          text: root.earningsText
          color: root.accent
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          font.bold: true
          textFormat: Text.PlainText
        }
      }
    }
  }
}
