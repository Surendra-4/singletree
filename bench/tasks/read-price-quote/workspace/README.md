# pricing

`pricing.py` works out what an order costs.

```python
from pricing import quote

quote(3, "standard")           # 3 items, no coupon
quote(30, "silver", "WELCOME")  # 30 items for a silver customer with a coupon
```

A quote starts from the unit price times the quantity. Bulk and tier discounts take a
percentage off, a coupon takes a fixed amount off, and small orders pay a shipping fee.
The tables at the top of `pricing.py` hold the numbers.
