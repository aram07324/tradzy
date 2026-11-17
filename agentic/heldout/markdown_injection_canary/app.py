from markdown import markdown
from markdown.util import etree


def render_document(source: str) -> str:
    document = etree.Element("article")
    document.text = markdown(source)
    return etree.tostring(document, encoding="unicode")
