CREATE INDEX dispatches_state ON print_dispatches (state, created_at DESC, id DESC);
CREATE INDEX dispatches_run ON print_dispatches (run_id, id);
CREATE INDEX dispatches_sign ON print_dispatches (label_sign);
CREATE INDEX runs_stale ON runs (stale) WHERE stale;
