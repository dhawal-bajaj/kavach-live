# NPCI UPI Dispute Resolution — UDIR, URCS & Chargeback Norms

## 1. Unified Dispute and Issue Resolution (UDIR) & URCS
- **URCS (Unified Reconciliation and Claims System)** and **UDIR (Unified Dispute and Issue Resolution)** are NPCI's centralized inter-bank frameworks that process failed, pending, erroneous, and fraudulent UPI disputes across Remitter Banks, Beneficiary Banks, and Payment Service Providers (PSPs).
- For technical failures (money debited from remitter account but not credited to beneficiary), banks and NPCI trigger automated **T+1 / T+5 auto-reversal** via UDIR; if delayed beyond T+1 working day for failed transactions, RBI rules mandate compensation of INR 100 per day of delay.

## 2. UPI Chargeback Windows & Turnaround Time (TAT)
- **Standard Chargeback Filing Window:** A remitting bank can raise a UPI chargeback / wrong-payment reversal request within **45 calendar days** from the transaction date.
- **Beneficiary Bank Response TAT:** Once a chargeback is logged in URCS/UDIR, the beneficiary (receiving) bank must respond or furnish valid proof within **15 calendar days**, failing which the reversal auto-settles in favor of the remitting customer.
- **Good Faith Chargeback (RGNB):** Where automated chargebacks hit technical routing caps (such as CD1/CD2 limits), the remitting bank can raise a Good Faith Negative Chargeback for genuine fraud or merchant non-delivery disputes.

## 3. Mandatory Evidence for a Bank Chargeback Packet
To ensure a UPI dispute or fraud chargeback is not rejected for incomplete documentation, the remitting bank requires:
1. **12-digit UTR (Unique Transaction Reference)** / UPI Transaction ID.
2. **Exact Date, Timestamp, and Amount (INR)** of the disputed debit.
3. **Payer VPA (UPI ID) & Account/IFSC**, plus **Payee VPA / Beneficiary Bank** details.
4. **1930 / NCRP Acknowledgement Number** (for cyber fraud disputes) or merchant invoice/chat proof (for merchant disputes).
5. **Customer Dispute Statement** confirming whether the transaction was unauthorised, coerced, or failed/non-delivered.
