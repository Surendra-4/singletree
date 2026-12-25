#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

# (file, old text, new text)
edits = [
    (
        "fmt.py",
        "def format_price(amount):\n",
        'CURRENCIES = ("USD", "EUR", "GBP")\n\n\ndef format_price(amount, currency="USD"):\n',
    ),
    (
        "fmt.py",
        '    return f"{amount / 100:.2f} USD"\n',
        "    if currency not in CURRENCIES:\n"
        '        raise ValueError(f"unknown currency: {currency!r}")\n'
        '    return f"{amount / 100:.2f} {currency}"\n',
    ),
    (
        "invoice.py",
        'format_price(item["price"])',
        'format_price(item["price"], order["currency"])',
    ),
    (
        "invoice.py",
        'format_price(item["qty"] * item["price"])',
        'format_price(item["qty"] * item["price"], order["currency"])',
    ),
    (
        "receipt.py",
        "format_price(order_total(order))",
        'format_price(order_total(order), order["currency"])',
    ),
]
for name, old, new in edits:
    path = Path(name)
    source = path.read_text()
    assert source.count(old) == 1, (name, old)
    path.write_text(source.replace(old, new))
EOF
