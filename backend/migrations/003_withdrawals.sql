-- Physical label withdrawal and print-room handoff receipts.
-- The role check is replaced so the print-room account can be provisioned.
ALTER TABLE users DROP CONSTRAINT users_role_check;
ALTER TABLE users ADD CONSTRAINT users_role_check
    CHECK (role IN ('analyst','reviewer','reader','printroom'));

-- A tombstone per physical label sign. The sign number is the row id and is
-- shared across every batch that reuses the same physical box label.
CREATE TABLE withdrawn_labels (
    label_sign text PRIMARY KEY,
    withdrawn_by uuid REFERENCES users(id),
    reason text NOT NULL CHECK (char_length(reason) BETWEEN 8 AND 600),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Print-room dispatches are derived from an approved, eligible run. One
-- dispatch per physical label sign per run keeps receipt entry idempotent.
CREATE TABLE print_dispatches (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id),
    label_sign text NOT NULL,
    recommendation text NOT NULL CHECK (recommendation IN ('reprint','keep')),
    accepted_f1 double precision NOT NULL,
    state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','received','stopped')),
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    receipt_note text,
    receipt_by uuid REFERENCES users(id),
    received_at timestamptz,
    UNIQUE (run_id, label_sign),
    CHECK ((state='received') = (received_at IS NOT NULL AND receipt_by IS NOT NULL)),
    CHECK ((state='received') = (receipt_note IS NOT NULL))
);

-- Existing runs and reviews were produced before withdrawal existed. New
-- withdrawals flip this flag so a retrained, revalidated run is required.
ALTER TABLE runs ADD COLUMN stale boolean NOT NULL DEFAULT false;
