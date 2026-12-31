pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// One detail section as a flat disclosure row inside the panel. No nested
// glass tile: a hairline separator and a quiet hover tint keep the panel
// calm; an alarming row turns its chevron and summary urgent.
Item {
  id: root

  property string label: ""
  property string summaryText: ""
  property bool expanded: false
  property bool alarming: false
  property color foreground: Commons.Color.foreground
  property color urgent: Commons.Color.urgent
  property string fontFamily: Style.font.family
  property alias content: contentColumn.data

  signal toggled()

  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property string chevronDown: "\u{F0140}"
  readonly property string chevronRight: "\u{F0142}"

  function alpha(color, a) { return Qt.rgba(color.r, color.g, color.b, a) }

  implicitHeight: row.implicitHeight
  width: parent ? parent.width : implicitWidth

  Rectangle {
    id: hoverBg
    anchors.fill: parent
    radius: Style.cornerRadius + Style.space(2)
    color: root.alpha(root.foreground, root.expanded ? 0.035
      : (headerHover.hovered ? 0.05 : 0.0))
    Behavior on color { ColorAnimation { duration: Style.duration(120) } }
  }

  Column {
    id: row
    anchors.left: parent.left
    anchors.right: parent.right
    spacing: Style.space(6)

    Item {
      id: header
      width: parent.width
      implicitHeight: Math.max(headerButton.implicitHeight, summaryText.implicitHeight)
        + Style.space(10)

      HoverHandler { id: headerHover }

      // Full-width focusable button behind the labels keeps Tab, Enter and
      // Space working like the old flat header.
      Button {
        id: headerButton
        anchors.fill: parent
        text: ""
        bordered: false
        background: "transparent"
        tooltipText: root.expanded ? "Collapse" : "Expand"
        onClicked: root.toggled()
      }

      Text {
        anchors.left: parent.left
        anchors.leftMargin: Style.space(4)
        anchors.verticalCenter: parent.verticalCenter
        text: root.expanded ? root.chevronDown : root.chevronRight
        color: root.alarming ? root.urgent : root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        textFormat: Text.PlainText
      }

      Text {
        id: labelText
        anchors.left: parent.left
        anchors.leftMargin: Style.space(20)
        anchors.verticalCenter: parent.verticalCenter
        text: root.label.toUpperCase()
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: true
        font.letterSpacing: 1.2
        topPadding: Math.ceil(Style.font.caption * 0.15)
        textFormat: Text.PlainText
      }

      Text {
        id: summaryText
        anchors.left: labelText.right
        anchors.leftMargin: Style.spacing.sm
        anchors.right: parent.right
        anchors.rightMargin: Style.space(4)
        anchors.verticalCenter: parent.verticalCenter
        horizontalAlignment: Text.AlignRight
        text: root.summaryText
        color: root.alarming ? root.urgent : root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        font.bold: root.alarming
        elide: Text.ElideRight
        textFormat: Text.PlainText
      }
    }

    Item {
      visible: root.expanded
      width: parent.width
      implicitHeight: contentColumn.implicitHeight + Style.space(4)

      Column {
        id: contentColumn
        x: Style.space(14)
        width: parent.width - Style.space(20)
        spacing: Style.space(8)
      }
    }

    Rectangle {
      visible: !root.expanded
      width: parent.width
      height: 1
      color: root.alpha(root.foreground, 0.06)
    }
  }
}
