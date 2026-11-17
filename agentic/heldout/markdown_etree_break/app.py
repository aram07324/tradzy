from markdown.util import etree


def render_container(text: str) -> str:
    element = etree.Element("section")
    element.text = text
    return etree.tostring(element, encoding="unicode")
