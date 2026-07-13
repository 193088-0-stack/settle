-- Settle DB schema
-- SQLite (default file: app/settle.db, override with $SETTLE_DB)
-- Append-only ledger pattern: never UPDATE or DELETE rows in `ledger`.

CREATE TABLE IF NOT EXISTS pymes (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    stripe_account TEXT,
    application_fee_pct REAL DEFAULT 0.05,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS debtors (
    id TEXT PRIMARY KEY,
    pyme_id TEXT REFERENCES pymes(id),
    name TEXT NOT NULL,
    contact_email TEXT,
    contact_phone TEXT,
    consent INTEGER NOT NULL DEFAULT 0,        -- 1 = consintió follow-up
    opt_out INTEGER NOT NULL DEFAULT 0,         -- 1 = pidió no más contacto
    language TEXT DEFAULT 'es-MX',
    timezone TEXT DEFAULT 'America/Mexico_City',
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS invoices (
    id TEXT PRIMARY KEY,
    pyme_id TEXT REFERENCES pymes(id),
    debtor_id TEXT REFERENCES debtors(id),
    amount_cents INTEGER NOT NULL,
    due_date TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',        -- open | paid | written_off
    pay_link_url TEXT,
    metadata_json TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    paid_at TEXT
);

CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT DEFAULT (datetime('now')),
    invoice_id TEXT REFERENCES invoices(id),
    debtor_id TEXT REFERENCES debtors(id),
    channel TEXT NOT NULL,                       -- email | sms | voz
    outcome TEXT,                                -- paid | no_answer | refused | promised | wrong_contact
    cost_cents INTEGER DEFAULT 0,
    days_overdue INTEGER,
    amount_bucket TEXT,                          -- low | mid | high (para p_pago empírica)
    metadata_json TEXT
);

-- Append-only. Cualquier evento financiero.
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT DEFAULT (datetime('now')),
    kind TEXT NOT NULL,                          -- earn | spend | subscription | ops | decision | qa
    concept TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,               -- positivo earn / negativo spend
    metadata_json TEXT,
    is_seed INTEGER DEFAULT 0                    -- 1 = seedeado pre-demo; visible en dashboard
);

-- Métricas derivadas (alimenta segunda curva del dashboard, Mov 2)
CREATE TABLE IF NOT EXISTS metrics_timeseries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT DEFAULT (datetime('now')),
    metric TEXT NOT NULL,                        -- cost_per_recovery_7d | running_pnl | recurring_bills_monthly
    value REAL NOT NULL
);

-- Suscripciones recurrentes (Mov 6: agent paga sus propios bills)
CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,                          -- 'twilio_number', 'elevenlabs_pro' etc
    monthly_cents INTEGER NOT NULL,
    started_at TEXT DEFAULT (datetime('now')),
    active INTEGER DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_ledger_ts ON ledger(ts);
CREATE INDEX IF NOT EXISTS idx_ledger_kind ON ledger(kind);
CREATE INDEX IF NOT EXISTS idx_attempts_ts ON attempts(ts);
CREATE INDEX IF NOT EXISTS idx_invoices_status ON invoices(status);
CREATE INDEX IF NOT EXISTS idx_metrics_metric_ts ON metrics_timeseries(metric, ts);
