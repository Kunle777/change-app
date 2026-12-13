# Historical financial-schema cleanup

The active MVP has no financial-management functionality. The historical Alembic revision `c814f9a1d70e_remove_savings_paystack.py` removes:

- Tables: `pending_deposits`, `savings_transactions`, `platform_revenue`, and `savings_vaults`.
- `feature_entitlements.savings_enabled`.
- User columns: `paystack_customer_code`, `dva_account_number`, `dva_bank_name`, `dva_account_name`, `paystack_recipient_code`, `payout_bank_code`, `payout_account_number`, `payout_account_name`, `kyc_verified_name`, and `kyc_status`.
- Enum types: `pending_deposit_status`, `transaction_type`, `transaction_status`, `vault_status`, and `kyc_status`.

Dropping the tables also removes their primary/foreign-key constraints and indexes. The shared `feature_entitlements` and `users` tables remain.

The read-only preflight on 2026-12-13 found the configured Supabase database at revision `e4b7c2d9f1a3`, with this cleanup revision in its ancestry and none of the listed objects remaining. No migration was executed during that check. Re-verify the target revision and schema before any future database operation. The upgrade permanently removes data in the listed objects; downgrade recreates empty legacy schema and cannot restore data.
