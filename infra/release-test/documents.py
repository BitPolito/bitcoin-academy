"""Small course documents, written for this test. Each has one invented fact that no model knows."""
from pathlib import Path

import docx
import pptx
import pymupdf

MINING = {
    "Proof of work": [
        "Miners collect transactions into a block and look for a nonce that makes the hash of the "
        "block header smaller than the target. Nobody can predict which nonce works, so a miner has "
        "to try many of them. The work is hard to do and easy to check: one hash is enough to verify it.",
        "In the exercise network of BitPolito, called Lanterna, the target is very high, so a new "
        "block is found every 37 seconds. Students can watch the whole process during one lesson.",
    ],
    "Difficulty adjustment": [
        "Bitcoin changes the difficulty every 2016 blocks. If the last 2016 blocks took less than two "
        "weeks, the difficulty goes up. If they took longer, it goes down. In this way the average "
        "time between two blocks stays close to ten minutes, even when miners join or leave.",
        "The adjustment has a limit: one step can change the difficulty by a factor of four at most. "
        "This protects the network from sudden changes and from wrong timestamps in block headers.",
    ],
    "Block reward": [
        "The miner of a block receives new bitcoins and the fees of the transactions in the block. "
        "The amount of new bitcoins halves every 210000 blocks, about four years. After many "
        "halvings the reward will consist of transaction fees only.",
    ],
}
WALLETS = {
    "Keys and addresses": [
        "A wallet stores private keys, not coins",
        "The public key is derived from the private key with elliptic curve multiplication",
        "An address is a short encoding of a public key or of a script",
    ],
    "Backup of a wallet": [
        "A seed phrase of 12 or 24 words restores every key of the wallet",
        "Write the phrase on paper and never type it on a website",
        "The practice wallet of BitPolito is called Cardo and its paper backup is kept in locker 58",
    ],
    "Hardware wallets": [
        "A hardware wallet signs transactions inside a separate device",
        "The private key never leaves the device, so malware on the computer cannot read it",
    ],
}
LIGHTNING = [
    "The Lightning Network moves payments out of the blockchain. Two users open a payment channel "
    "with one transaction on the blockchain, then they update the balance of the channel as many "
    "times as they like, and close it with a second transaction.",
    "A payment can cross several channels. Hash time-locked contracts make every hop safe: a node "
    "gets its money only if it forwards the payment, and gets a refund when the time ends.",
]
NODES = [
    ("Node", "City", "Open channels"),
    ("Monviso", "Turin", "83 open channels"),
    ("Gran Paradiso", "Aosta", "21 open channels"),
]


def write_pdf(path: Path, copies: int = 1) -> Path:
    """Write the mining lecture; more copies give a document that takes longer to process.

    Each copy names its part in every line: the pipeline removes a line that is on 30% of the
    pages, as a header or footer, and would leave no text.
    """
    pdf = pymupdf.open()
    for copy in range(copies):
        part = "" if copies == 1 else f"Part {copy + 1}. "
        html = f"<h1>{part}Bitcoin mining</h1>"
        for title, paragraphs in MINING.items():
            html += f"<h2>{part}{title}</h2>"
            html += "".join(f"<p>{part}{text}</p>" for text in paragraphs)
        page = pdf.new_page()
        spare, _ = page.insert_htmlbox(page.rect + (50, 50, -50, -50), html)
        assert spare >= 0, "the text does not fit in the page"
    pdf.save(path)
    return path


def write_pptx(path: Path) -> Path:
    deck = pptx.Presentation()
    for title, points in WALLETS.items():
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = "\n".join(points)
    deck.save(path)
    return path


def write_docx(path: Path) -> Path:
    document = docx.Document()
    document.add_heading("The Lightning Network", level=1)
    for text in LIGHTNING:
        document.add_paragraph(text)
    document.add_heading("The nodes of the BitPolito laboratory", level=2)
    table = document.add_table(rows=0, cols=3)
    for row in NODES:
        for cell, text in zip(table.add_row().cells, row):
            cell.text = text
    document.save(path)
    return path
