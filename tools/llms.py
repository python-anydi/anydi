"""Preserve Material tab labels and diagram languages in Markdown exports."""

from bs4 import BeautifulSoup
from mkdocs_llmstxt import autoclean


def preprocess(soup: BeautifulSoup, _output: str) -> None:
    # Move each label next to its example before autoclean removes the tab bar.
    for tabs in soup.select(".tabbed-set"):
        labels = tabs.select(":scope > .tabbed-labels > label")
        blocks = tabs.select(":scope > .tabbed-content > .tabbed-block")
        for label, block in zip(labels, blocks, strict=True):
            title = soup.new_tag("p")
            title.string = label.get_text(strip=True)
            block.insert(0, title)

    for diagram in soup.select("pre.mermaid"):
        diagram.get_attribute_list("class").append("language-mermaid")

    # Keep API qualifiers such as async and property in the heading.
    for labels in soup.select("span.doc-labels"):
        labels.replace_with(f" ({labels.get_text(' ', strip=True)})")

    autoclean(soup)
