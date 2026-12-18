-- Model registry schema. Runs at every user-api start, so each statement is
-- idempotent. Creates the registry on a new installation and repairs old rows.
CREATE TABLE IF NOT EXISTS models (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100) UNIQUE NOT NULL,
    display_name VARCHAR(200) NOT NULL,
    description TEXT,
    file_path VARCHAR(500) NOT NULL,
    file_size BIGINT,
    version VARCHAR(50),
    model_type VARCHAR(50) DEFAULT 'yolo11',
    is_default BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    is_public BOOLEAN NOT NULL DEFAULT FALSE,
    uploaded_by INTEGER REFERENCES users(id),
    accuracy_metrics JSONB,
    supported_classes JSONB,
    training_data_info TEXT,
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);

-- Older installations may predate these columns.
ALTER TABLE models ADD COLUMN IF NOT EXISTS is_public BOOLEAN NOT NULL DEFAULT FALSE;
-- SHA-256 of the weights when the row last became the global default.
ALTER TABLE models ADD COLUMN IF NOT EXISTS file_sha256 VARCHAR(64);

-- The global default is what every tenant runs: it is always public. Rows
-- written before this rule (deploys, admin registrations) were private.
UPDATE models SET is_public = TRUE WHERE is_default AND is_public IS NOT TRUE;

-- One row per change of the global default: promote, bootstrap or rollback.
CREATE TABLE IF NOT EXISTS model_deployments (
    id SERIAL PRIMARY KEY,
    model_name VARCHAR(100) NOT NULL,
    action VARCHAR(20) NOT NULL,
    gate VARCHAR(100) NOT NULL,
    previous_model VARCHAR(100),
    file_sha256 VARCHAR(64),
    reason TEXT,
    actor VARCHAR(255),
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);

-- A default chosen before this table existed counts as deployed, so that it
-- can be the target of a rollback. Its weights were never hashed here.
INSERT INTO model_deployments (model_name, action, gate)
SELECT m.name, 'baseline', 'default before deployment audit'
FROM models m
WHERE m.is_default AND m.is_active
  AND NOT EXISTS (SELECT 1 FROM model_deployments d WHERE d.model_name = m.name);
