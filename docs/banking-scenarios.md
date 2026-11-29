# Synthetic banking scenarios

The bank includes 48 fictional customers across India and the US. The original
27 Indian customers keep their IDs and account histories. New Indian customers
occupy `NXC-0028` through `NXC-0036`. US customers occupy `NXC-0037` through
`NXC-0048`. Profiles include country and masked contact information. The new
fixtures use INR or USD in whole currency units and reflect a 1 October 2026
snapshot.

| Scenario | Customer | Tool sequence and expected result |
| --- | --- | --- |
| Duplicate UPI purchase | `NXC-0028` | `list_transactions` on `NXA-100028` shows two same-day UPI debits for the same merchant. Open a dispute for one posted debit. |
| Indian business cash flow and holds | `NXC-0029` | `list_accounts` shows a current account with a ₹12,500 hold. Read RTGS supplier payments and merchant deposits on `NXA-100029`. |
| Re-KYC and application follow-up | `NXC-0030` | `get_kyc_status` shows an address document due. `list_applications` shows a home-loan application awaiting documents. |
| Duplicate US debit-card charge | `NXC-0037` | `list_accounts` shows checking and savings. Read ACH payroll and duplicate card debits on `NXA-100037`. The checking account has a $175 hold. |
| Returned mobile check deposit | `NXC-0039` | `list_transactions` on `NXA-100039` shows a $450 check deposit and an equal debit when the check is returned. |
| US mortgage and auto-loan servicing | `NXC-0040`, `NXC-0043` | `list_accounts` shows USD fixed-rate loans. Match the scheduled payment to an ACH debit on the customer's checking account. |
| Thin credit history and incomplete KYC | `NXC-0041` | `get_bureau_summary` returns `no_history` with a null score. Use `get_kyc_status` for pending documents. |
| Merchant refund | `NXC-0044` | Read `NXA-100044` to see the debit and subsequent card refund as separate ledger entries. |
| Overdrawn or dormant deposit account | `NXC-0045`, `NXC-0046` | The first profile has a checking balance of −$35 after an ACH debit. The second has dormant savings with no transactions in the current statement period. |

## Open and follow a dispute

1. In a local environment, use an authorized scope that includes `NXC-0037`.
   Run `list_transactions` on `NXA-100037` for 3 September 2026. The two
   $84 debit-card entries are `NXT-100037-0003` and `NXT-100037-0004`.
2. Submit `create_case` through the trusted approval flow with the arguments below.
   The bank checks ownership of the linked transaction and returns an open case.
3. Use `get_case` to read the case, then `add_case_note` or `escalate_case`
   with a separate approval when the scenario calls for follow-up. Replay an
   unchanged submission with the same idempotency key to retrieve the original
   case instead of opening a duplicate.

```json
{
  "request": {
    "payload": {
      "customer_id": "NXC-0037",
      "category": "TRANSACTION_DISPUTE",
      "priority": "NORMAL",
      "summary": "Customer reports a duplicate synthetic debit-card purchase.",
      "related_transaction_id": "NXT-100037-0003"
    },
    "idempotency_key": "synthetic-dispute-demo-0037"
  }
}
```

The dispute, notes and escalation are durable training records. Balances,
holds and statement transactions are read-only snapshots. Dispute intake
leaves them unchanged.
