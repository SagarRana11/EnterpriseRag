---
code: PY-SPC-012
version: 4.2
owner: Payment Technology
effective: 2026-08-20
---

Payment Message Specification
=============================

Synthetic test data. How the payment hub talks to card switches (ISO 8583), banks (ISO 20022) and merchants (webhooks).

1. Card messages
----------------

### 1.1 Data elements we require

| DE | Name | Format | 0100 | 0200 | 0420 | Notes |
|---:|---|:---:|:---:|:---:|:---:|---|
| 2 | Primary account number | n..19 | M | M | M | Never logged; token in `hub_token` |
| 3 | Processing code | n 6 | M | M | M | `000000` purchase \| `010000` cash \| `200000` refund |
| 4 | Amount, transaction | n 12 | M | M | M | Minor units: INR 1,250.50 is `000000125050` |
| 11 | System trace number | n 6 | M | M | C | Unique per terminal per day |
| 22 | POS entry mode | n 3 | M | M | - | `051` chip \| `071` contactless \| `812` e-commerce |
| 39 | Response code | an 2 | - | M | M | See 1.2 |
| 55 | Chip data | b..255 | C | C | - | Required when DE 22 starts with `05` or `07` |
| 90 | Original data | n 42 | - | - | M | MTI + DE 11 + DE 7 of the original |

M = mandatory, C = conditional, - = not sent.

### 1.2 Response codes and retries

| Code | Meaning | Retry? | Wait | Shown to the customer |
|---|---|---|---|---|
| 05 | Do not honour | No | - | "Your bank declined the payment." |
| 51 | Insufficient funds | Yes, once | 24 h | "Not enough balance." |
| 54 | Expired card | No | - | "Your card has expired." |
| 61 | Amount limit exceeded | No | - | "The amount is above your card limit." |
| 91 | Issuer unavailable | Yes, max 3 | 2 s, 8 s, 32 s | "Please try again." |
| 96 | System error | Yes, max 2 | 5 s, 30 s | "Please try again." |

> **Reversal rule.** If no 0210 arrives within **25 seconds**, send a 0420. Repeat it every 60 seconds, at most 5 times.
> After the fifth try, open break `RB-202` (see PY-STD-021).

2. Bank messages
----------------

1. Payouts use `pacs.008.001.08`.
   - `EndToEndId` is our payout number, 16 to 35 characters.
   - `SttlmMtd` is always `CLRG`.
     - Exception: RTGS above INR 50 crore uses `INDA`.
2. Returns use `pacs.004`. The reason codes are:

   | Code | Meaning | Our action |
   |---|---|---|
   | AC01 | Wrong account number | Block the beneficiary |
   | AC04 | Closed account | Block the beneficiary |
   | AM04 | Not enough funds | Retry at the next cycle |
   | MS03 | No reason given | Open a manual ticket |

3. Status answers use `pacs.002`.

```xml
<!-- Shortened example: payout PYT-20261006-000418 -->
<CdtTrfTxInf>
  <PmtId><EndToEndId>PYT-20261006-000418</EndToEndId></PmtId>
  <IntrBkSttlmAmt Ccy="INR">4262613.93</IntrBkSttlmAmt>
  <ChrgBr>SLEV</ChrgBr>
  <Cdtr><Nm>MRC-20418</Nm></Cdtr>
</CdtTrfTxInf>
```

3. Webhooks
-----------

### 3.1 Signature

The header `X-Mrd-Signature` holds $\mathrm{HMAC\_SHA256}(k, t \Vert \text{"."} \Vert body)$, where $t$ is the Unix time in `X-Mrd-Time`. Reject a call when $|now - t| > 300$ seconds.

```python
# A line that starts with a hash is a comment here, not a heading
def verify(key: bytes, t: str, body: bytes, sig: str) -> bool:
    want = hmac.new(key, t.encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, sig)
```

### 3.2 Delivery

We try 8 times: at once, then after 10 s, 1 min, 5 min, 30 min, 2 h, 6 h and 24 h. A call counts as delivered when the answer is `2xx` within 4 seconds.[^dup]

<table>
<tr><th>Event</th><th>Sent when</th><th>Final?</th></tr>
<tr><td>payment.pending</td><td>Deemed success</td><td>No</td></tr>
<tr><td>payment.captured</td><td>Money is confirmed</td><td>Yes</td></tr>
<tr><td>refund.failed</td><td>Bank returned the refund</td><td>No, retried for 3 days</td></tr>
</table>

### 3.3 States of a payment

```mermaid
stateDiagram-v2
  created --> authorised: issuer says yes
  created --> failed: issuer says no
  authorised --> captured: within 7 days
  authorised --> voided: day 7 passed
  captured --> refunded
  captured --> disputed
  disputed --> captured: merchant wins
```

4. Release checklist
--------------------

- [x] Certificates valid for more than 45 days
- [x] Replay test with 10,000 messages
- [ ] Fallback to the Hyderabad site tested (planned for 9 January 2027)

[^dup]: Events can arrive twice or in the wrong order. Use `event_id` to drop copies; we keep it unique for 90 days.
