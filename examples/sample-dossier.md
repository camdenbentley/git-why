# Why: get_shipping_rate (shop/shipping.py:12-32)

Revision: `4eb0f5556942` · Ages as of 2026-12-30. All dates are UTC.

## Summary

- **Changes:** 6 commit(s), +38 / -17 lines
- **Period:** 2025-03-04 to 2026-12-20
- **Authors:** Maya Chen (3), Priya Nair (2), Luis Ortega (1)
- **Formatting or minor cleanup:** 1 commit(s)
- **Current lines:** 21

## File history

- 2025-11-20 `eccbe38b`: `shop/rates.py` → `shop/shipping.py` (rename, Priya Nair)

## Reverts and reintroductions

- c315634e reverts 695e457d (explicit commit message).
- eaa0e370 reintroduces 4 line(s), originally added in 695e457d, removed in c315634e.

## Issues, pull requests and links

| Reference | Type | Relation | Sources | URL |
| --- | --- | --- | --- | --- |
| SHOP-188 | ticket | mentions | c07ce287 |  |
| https://example.com/engineering/shipping-cache | url | mentions | c07ce287 | https://example.com/engineering/shipping-cache |
| #88 | pull request | mentions | c07ce287 | https://github.com/acme/shop/pull/88 |
| #73 | issue or pr | closes | eaa0e370 | https://github.com/acme/shop/issues/73 |
| #81 | issue or pr | closes | eaa0e370 | https://github.com/acme/shop/issues/81 |
| #66 | issue or pr | mentions | eaa0e370 | https://github.com/acme/shop/issues/66 |
| #60 | issue or pr | closes | c315634e | https://github.com/acme/shop/issues/60 |
| #57 | issue or pr | mentions | 695e457d | https://github.com/acme/shop/issues/57 |
| SHOP-101 | ticket | mentions | d71754da |  |
| #94 | issue or pr | mentions | line 23 | https://github.com/acme/shop/issues/94 |

## Unresolved comments

| Line | Tag | Comment |
| --- | --- | --- |
| 23 | HACK | HACK: legacy carriers omit regional currencies (#94). |
| 24 | TODO | TODO: remove the USD fallback after migration to carrier API v3. |

## Files that change together

Based on 6 commit(s); excludes root commits and commits touching too many files.

| File | Shared commits | Share | Last shared change |
| --- | --- | --- | --- |
| tests/test_shipping.py | 5 | 83.3% | 2026-12-15 |
| config/shipping.ini | 1 | 16.7% | 2026-02-12 |
| shop/cache.py | 1 | 16.7% | 2026-12-15 |

## Blame

| Author | Lines | Share | Oldest | Newest |
| --- | --- | --- | --- | --- |
| Maya Chen | 12 | 57.1% | 2025-03-04 | 2026-02-12 |
| Priya Nair | 8 | 38.1% | 2026-12-15 | 2026-12-15 |
| Luis Ortega | 1 | 4.8% | 2026-12-20 | 2026-12-20 |

Line ages: 9 under 30 days, 0 30–179 days, 10 180–364 days, 2 365 days or more.

| Lines | Commit | Author | Date | Age (days) | Subject |
| --- | --- | --- | --- | --- | --- |
| 12 | d71754da | Maya Chen | 2025-03-04 | 665 | Add shipping rate lookup |
| 13-15 | c07ce287 | Priya Nair | 2026-12-15 | 14 | Cache rates and fall back to USD for legacy carriers |
| 16 | d71754da | Maya Chen | 2025-03-04 | 665 | Add shipping rate lookup |
| 17-22 | eaa0e370 | Maya Chen | 2026-02-12 | 320 | Restore retries within a shared deadline |
| 23-25 | c07ce287 | Priya Nair | 2026-12-15 | 14 | Cache rates and fall back to USD for legacy carriers |
| 26 | 4eb0f555 | Luis Ortega | 2026-12-20 | 9 | Format shipping module |
| 27-28 | c07ce287 | Priya Nair | 2026-12-15 | 14 | Cache rates and fall back to USD for legacy carriers |
| 29-32 | eaa0e370 | Maya Chen | 2026-02-12 | 320 | Restore retries within a shared deadline |

## Churn by month

| Month | Commits | Added | Deleted |
| --- | --- | --- | --- |
| 2025-03 | 1 | 5 | 0 |
| 2025-09 | 2 | 12 | 12 |
| 2026-02 | 1 | 11 | 3 |
| 2026-12 | 2 | 10 | 2 |

## Commit history (newest first)

### 4eb0f555 — Format shipping module

Luis Ortega · 2026-12-20 · `shop/shipping.py` · +1 / -1 · priority 3

```diff
@@ -23,7 +23,7 @@
             # HACK: legacy carriers omit regional currencies (#94).
             # TODO: remove the USD fallback after migration to carrier API v3.
             rates = payload["rates"]
-            rate = rates.get(currency, rates.get("USD") )
+            rate = rates.get(currency, rates.get("USD"))
             cache_put(order_id, currency, rate)
             return rate
         except TimeoutError:
```

### c07ce287 — Cache rates and fall back to USD for legacy carriers

Priya Nair · 2026-12-15 · `shop/shipping.py` · +9 / -1 · priority 51

```
Some legacy carrier responses omit regional currencies.
The cache reduces carrier calls during checkout refreshes.
Implements SHOP-188. See https://example.com/engineering/shipping-cache.
Previous cache design: https://github.com/acme/shop/pull/88.
```

```diff
@@ -10,4 +12,7 @@
 def get_shipping_rate(order_id, currency="USD"):
+    cached = cache_get(order_id, currency)
+    if cached is not None:
+        return cached
     url = f"https://shipping.internal/rates/{order_id}"
     deadline = time.monotonic() + TIMEOUT_SECONDS
     for attempt in range(3):
@@ -15,7 +20,12 @@
             remaining = max(0.1, deadline - time.monotonic())
             with urlopen(url, timeout=remaining) as response:
                 payload = json.load(response)
-            return payload["rates"][currency]
+            # HACK: legacy carriers omit regional currencies (#94).
+            # TODO: remove the USD fallback after migration to carrier API v3.
+            rates = payload["rates"]
+            rate = rates.get(currency, rates.get("USD") )
+            cache_put(order_id, currency, rate)
+            return rate
         except TimeoutError:
             if attempt == 2:
                 raise
```

### eaa0e370 — Restore retries within a shared deadline

Maya Chen · 2026-02-12 · `shop/shipping.py` · +11 / -3 · priority 62

```
The carrier now supports idempotent rate requests. All attempts share one
30-second deadline so checkout cannot wait for 90 seconds.
Closes #73, #81. Supersedes GH-66.
```

```diff
@@ -10,5 +10,13 @@
 def get_shipping_rate(order_id, currency="USD"):
     url = f"https://shipping.internal/rates/{order_id}"
-    with urlopen(url, timeout=TIMEOUT_SECONDS) as response:
-        payload = json.load(response)
-    return payload["rates"][currency]
+    deadline = time.monotonic() + TIMEOUT_SECONDS
+    for attempt in range(3):
+        try:
+            remaining = max(0.1, deadline - time.monotonic())
+            with urlopen(url, timeout=remaining) as response:
+                payload = json.load(response)
+            return payload["rates"][currency]
+        except TimeoutError:
+            if attempt == 2:
+                raise
+            time.sleep(2 ** attempt)
```

### c315634e — Revert "Retry shipping requests with exponential backoff"

Priya Nair · 2025-09-03 · `shop/rates.py` · +3 / -9 · priority 55

```
This reverts commit 695e457d5be282a3e3be3a1dac836b478c197066.

Three consecutive 30-second attempts held checkout requests open for 90 seconds.
Fixes #60.
```

```diff
@@ -10,11 +10,5 @@
 def get_shipping_rate(order_id, currency="USD"):
     url = f"https://shipping.internal/rates/{order_id}"
-    for attempt in range(3):
-        try:
-            with urlopen(url, timeout=TIMEOUT_SECONDS) as response:
-                payload = json.load(response)
-            return payload["rates"][currency]
-        except TimeoutError:
-            if attempt == 2:
-                raise
-            time.sleep(2 ** attempt)
+    with urlopen(url, timeout=TIMEOUT_SECONDS) as response:
+        payload = json.load(response)
+    return payload["rates"][currency]
```

### 695e457d — Retry shipping requests with exponential backoff

Maya Chen · 2025-09-02 · `shop/rates.py` · +9 / -3 · priority 43

```
Transient timeouts should recover without showing an error to the customer.
Related to #57.
```

```diff
@@ -10,5 +10,11 @@
 def get_shipping_rate(order_id, currency="USD"):
     url = f"https://shipping.internal/rates/{order_id}"
-    with urlopen(url, timeout=TIMEOUT_SECONDS) as response:
-        payload = json.load(response)
-    return payload["rates"][currency]
+    for attempt in range(3):
+        try:
+            with urlopen(url, timeout=TIMEOUT_SECONDS) as response:
+                payload = json.load(response)
+            return payload["rates"][currency]
+        except TimeoutError:
+            if attempt == 2:
+                raise
+            time.sleep(2 ** attempt)
```

### d71754da — Add shipping rate lookup

Maya Chen · 2025-03-04 · `shop/rates.py` · +5 / -0 · priority 48

```
Checkout needs a shipping quote before showing the payment page. See SHOP-101.
```

```diff
@@ -0,0 +10,5 @@
+def get_shipping_rate(order_id, currency="USD"):
+    url = f"https://shipping.internal/rates/{order_id}"
+    with urlopen(url, timeout=TIMEOUT_SECONDS) as response:
+        payload = json.load(response)
+    return payload["rates"][currency]
```
