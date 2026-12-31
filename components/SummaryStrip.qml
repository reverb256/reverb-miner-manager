pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Shared fleet hero used by the panel. Mirrors the desktop card hero: big
// hashrate, animated expected-band meter, quiet power/poll columns and a
// segmented status rail instead of boxed chips.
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
  property var segments: []
  property real baselineRatio: -1
  property string baselineText: ""
  property bool baselineAlarming: false
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family

  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property color accent: Commons.Color.accent
  readonly property color muted: Commons.Color.muted
  readonly property bool motionOn: Style.duration(1) > 0
  readonly property real baselineFill: baselineRatio < 0 ? 0
    : Math.max(0.03, Math.min(1, baselineRatio))
  readonly property var fallbackChips: countsText !== ""
    ? [{ text: countsText, tone: countsAlarming ? "urgent" : "accent" }]
    : []
  readonly property var shownChips: chips && chips.length > 0 ? chips : fallbackChips
  readonly property var barSegments: {
    var out = []
    var list = root.segments && root.segments.length > 0 ? root.segments : []
    for (var i = 0; i < list.length; i++)
      if (Number(list[i].value || 0) > 0) out.push(list[i])
    return out
  }
  readonly property int segmentTotal: {
    var t = 0
    for (var i = 0; i < root.barSegments.length; i++) t += Number(root.barSegments[i].value || 0)
    return Math.max(1, t)
  }
  readonly property bool hasStatus: (root.segments && root.segments.length > 0)
    || root.shownChips.length > 0

  function alpha(color, amount) {
    return Qt.rgba(color.r, color.g, color.b, amount)
  }
  function segmentTone(tone) {
    if (tone === "accent") return root.accent
    if (tone === "paused" || tone === "muted") return root.dim
    return root.urgent
  }

  implicitHeight: surface.implicitHeight

  BorderSurface {
    id: surface
    anchors.left: parent.left
    anchors.right: parent.right
    radius: Style.cornerRadius + Style.space(6)
    color: root.alpha(root.foreground, 0.035)
    borderSpec: Border.flat(root.alpha(root.foreground, 0.07), 1)
    implicitHeight: heroColumn.implicitHeight + Style.space(24)
  }

  Column {
    id: heroColumn
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.top: parent.top
    anchors.topMargin: Style.space(13)
    anchors.leftMargin: Style.space(14)
    anchors.rightMargin: Style.space(14)
    spacing: Style.space(9)

    Item {
      width: parent.width
      implicitHeight: Math.max(hashColumn.implicitHeight, statsRow.implicitHeight)

      Column {
        id: hashColumn
        anchors.left: parent.left
        anchors.verticalCenter: parent.verticalCenter
        spacing: Style.space(2)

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
          text: root.totalText !== "" ? root.totalText : "—"
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.display
          font.bold: true
          textFormat: Text.PlainText
        }
      }

      Row {
        id: statsRow
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        spacing: Style.space(13)

        Column {
          width: Style.space(74)
          spacing: 1

          Text {
            width: parent.width
            horizontalAlignment: Text.AlignRight
            text: root.powerText !== "" ? root.powerText : "—"
            color: root.powerText !== "" && root.powerText !== "idle"
              ? root.foreground : root.dim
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

        Rectangle {
          width: 1
          height: Style.space(28)
          anchors.verticalCenter: parent.verticalCenter
          color: root.alpha(root.foreground, 0.08)
        }

        Column {
          width: Style.space(74)
          spacing: 1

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
      height: Style.space(4)

      Rectangle {
        anchors.fill: parent
        radius: height / 2
        color: root.alpha(root.foreground, 0.09)
      }

      Rectangle {
        visible: root.baselineRatio >= 0
        height: parent.height
        radius: parent.height / 2
        width: parent.width * root.baselineFill
        color: root.baselineAlarming ? root.urgent : root.accent
        Behavior on width {
          enabled: root.motionOn
          NumberAnimation { duration: Style.duration(180); easing.type: Easing.OutCubic }
        }
        Behavior on color { ColorAnimation { duration: Style.duration(120) } }
      }
    }

    Text {
      visible: root.baselineText !== ""
      width: parent.width
      text: root.baselineText
      color: root.baselineAlarming ? root.urgent : root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
      elide: Text.ElideRight
      textFormat: Text.PlainText
    }

    Item {
      width: parent.width
      implicitHeight: Style.space(20)

      Row {
        id: statusRow
        visible: root.hasStatus
        anchors.left: parent.left
        anchors.right: earningsRow.visible ? earningsRow.left : parent.right
        anchors.rightMargin: earningsRow.visible ? Style.space(8) : 0
        anchors.verticalCenter: parent.verticalCenter
        spacing: Style.space(10)

        Item {
          visible: root.barSegments.length > 0
          width: visible ? Style.space(84) : 0
          height: Style.space(6)
          anchors.verticalCenter: parent.verticalCenter

          Rectangle {
            anchors.fill: parent
            radius: height / 2
            color: root.alpha(root.foreground, 0.09)
          }

          Row {
            anchors.fill: parent
            spacing: Style.space(2)

            Repeater {
              model: root.barSegments

              Rectangle {
                required property var modelData
                height: parent.height
                radius: height / 2
                color: root.segmentTone(modelData.tone)
                width: Math.max(
                  root.barSegments.length > 1 ? 2 : 0,
                  (parent.width - (root.barSegments.length - 1) * Style.space(2))
                    * Number(modelData.value || 0) / root.segmentTotal
                )
                Behavior on width {
                  enabled: root.motionOn
                  NumberAnimation { duration: Style.duration(180); easing.type: Easing.OutCubic }
                }
              }
            }
          }
        }

        Row {
          anchors.verticalCenter: parent.verticalCenter
          spacing: Style.space(9)

          Repeater {
            model: root.segments && root.segments.length > 0 ? root.segments : root.shownChips

            Row {
              required property var modelData
              spacing: Style.space(4)

              Item {
                width: Style.space(5)
                height: Style.space(5)
                anchors.verticalCenter: parent.verticalCenter

                Rectangle {
                  anchors.centerIn: parent
                  width: Style.space(5)
                  height: width
                  radius: width / 2
                  color: root.segmentTone(modelData.tone)
                }
              }

              Text {
                text: String(modelData.label || modelData.text || "")
                color: modelData.tone === "paused" ? root.dim
                  : root.segmentTone(modelData.tone)
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                font.bold: modelData.tone !== "paused"
                textFormat: Text.PlainText
              }
            }
          }
        }
      }

      Text {
        visible: !root.hasStatus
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
