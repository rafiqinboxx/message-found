-- Reservation release on reconciliation.
--
-- Before this migration `_deny_reason` summed `exposure_json` for input_tokens,
-- output_tokens, posts and quota, and `exposure_json` was never rewritten. Those
-- four counters therefore accumulated every reservation ever made, including the
-- unused portion of successful calls, while `held_microusd` was correctly rewritten
-- to actual. Measured on paid smoke run 4: 696,000 output tokens reserved against
-- 41,234 actually used.
--
-- `exposure_json` is protected by `live_attempt_identity_immutable` and stays that
-- way: it remains the ORIGINAL reservation, recoverable for audit forever. Current
-- exposure moves to this new column, which is NULL until a validated reconciliation
-- writes actual usage into it. Readers take COALESCE(current_exposure_json,
-- exposure_json), so an unreconciled attempt still holds its full reservation.
ALTER TABLE live_attempts ADD COLUMN current_exposure_json TEXT;

-- Reconciliation happens exactly once. The column may go from NULL to a value, but
-- never from one value to a different one: a repeat reconciliation is idempotent and
-- a conflicting second result is rejected by the database itself, not only by code.
CREATE TRIGGER live_attempt_exposure_settles_once BEFORE UPDATE ON live_attempts
WHEN OLD.current_exposure_json IS NOT NULL
 AND NEW.current_exposure_json IS NOT OLD.current_exposure_json
BEGIN SELECT RAISE(ABORT, 'reconciled exposure is settled and cannot be rewritten'); END;
