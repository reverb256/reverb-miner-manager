pragma ComponentBehavior: Bound

import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// One panel section as a nested glass tile: the header stays a single compact
// line (chevron, small-caps label, right-aligned elided summary) and the
// section body lives behind the click as layered content in the same tile.
// The caller keeps its expanded content inside the default `content` alias so
// a collapsed section costs exactly one header line plus tile padding.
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

  implicitHeight: surface.implicitHeight
  width: parent ? parent.width : implicitWidth

  BorderSurface {
    id: surface
    anchors.left: parent.left
    anchors.right: parent.right
    radius: Style.cornerRadius + 4
    color: root.alpha(root.foreground, headerHover.hovered ? 0.05 : 0.032)
    borderSpec: root.alarming && !root.expanded
      ? Border.flat(root.alpha(root.urgent, 0.25), 1)
      : Border.none()

    Behavior on color { ColorAnimation { duration: Style.duration(120) } }

    implicitHeight: tileColumn.implicitHeight + Style.space(16)

    Column {
      id: tileColumn
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.top: parent.top
      anchors.topMargin: Style.space(8)
      anchors.leftMargin: Style.space(11)
      anchors.rightMargin: Style.space(11)
      spacing: Style.space(8)

      Item {
        id: header
        width: parent.width
        implicitHeight: Math.max(headerButton.implicitHeight, summaryText.implicitHeight)

        HoverHandler { id: headerHover }

        // Full-width focusable button behind the visible labels keeps Tab,
        // Enter and Space working like the old flat header.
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
          anchors.verticalCenter: parent.verticalCenter
          text: root.expanded ? root.chevronDown : root.chevronRight
          color: root.alarming ? root.urgent : root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          textFormat: Text.PlainText
        }

        Text {
          id: summaryText
          anchors.left: labelText.right
          anchors.leftMargin: Style.spacing.sm
          anchors.right: parent.right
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

        Text {
          id: labelText
          anchors.left: parent.left
          anchors.leftMargin: Style.spacing.sm + 2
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
      }

      Column {
        id: contentColumn
        visible: root.expanded
        width: parent.width
        spacing: Style.space(8)
      }
    }
  }
}
