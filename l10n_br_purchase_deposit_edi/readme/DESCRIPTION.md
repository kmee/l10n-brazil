Deducts the vendor deposits of `l10n_br_purchase_deposit` from the bill of an
imported fiscal document (NF-e and others read by `l10n_br_account_edi`) once
its lines are linked to the purchase order by `l10n_br_purchase_edi`.

The fiscal document keeps the full value of the goods. The deduction is a line
outside it, for what is left of each deposit of the linked orders, and the
installments declared by the document share the net amount to pay. A bill
never deducts more than its own amount: the rest stays for the next bills.
