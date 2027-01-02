# Expiry for compensatory leave

After running migrations, set `HORILLA_COMP_OFF_EXPIRY_DAYS` to a positive number of calendar days and restart the application and scheduler. The default is zero. Use this with a limited compensatory leave type without periodic resets. Existing eligibility and approval rules still apply.

For example, with a 30-day policy, a credit approved on 1 June can cover leave ending on 30 June. It expires at the start of 1 July in the site's time zone. Each approved request shows its own expiry date. The policy applies to new approvals only. Changing the interval or setting it back to zero leaves previous expiry dates intact. Existing undated balances remain undated.

The forecast and final approval check the later of today and the last requested date. A delayed scheduler cannot make an expired credit spendable. Among available days the earliest eligible expiry is used first, then undated days. A half day can be used on its own. The leave reset job removes any remaining expired amounts from the displayed balance on its next run, normally within four hours. Running it again does not deduct them twice.

Cancellation or rejection restores the original credits only while they are valid. Cancel leave charged to an award before reversing that award. An expired unused award can be reversed without taking days from a newer award.

Keep the compensatory type limited and free of resets while dated credits are outstanding. Process corrections through the approval and cancellation workflows. A direct edit of an aggregate leave balance does not assign or redistribute individual credits.
