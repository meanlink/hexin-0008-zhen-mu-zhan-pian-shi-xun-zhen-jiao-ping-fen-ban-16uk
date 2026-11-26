ALTER TABLE practice_slips
    ADD COLUMN verified_at TIMESTAMP NULL,
    ADD COLUMN verified_by VARCHAR(150) NULL,
    ADD COLUMN verify_baseline TEXT NULL,
    ADD COLUMN original_followup_felt VARCHAR(24) NULL,
    ADD COLUMN original_followup_ordinal INTEGER NULL;

CREATE TABLE IF NOT EXISTS practice_verifications (
    event_id VARCHAR(40) PRIMARY KEY,
    felt_code VARCHAR(24) NOT NULL,
    ordinal INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    followup_felt VARCHAR(24) NOT NULL,
    followup_ordinal INTEGER NOT NULL,
    score DOUBLE NOT NULL,
    source VARCHAR(12) NOT NULL,
    swap_key VARCHAR(64) NULL,
    actor VARCHAR(150) NOT NULL,
    occurred_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (felt_code,ordinal) REFERENCES stitches(felt_code,ordinal),
    UNIQUE (felt_code, ordinal, seq)
);

CREATE TABLE IF NOT EXISTS practice_swaps (
    request_key VARCHAR(64) PRIMARY KEY,
    status VARCHAR(12) NOT NULL,
    fingerprint VARCHAR(64) NOT NULL,
    requested_by VARCHAR(150) NOT NULL,
    result_json TEXT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

UPDATE practice_slips
   SET original_followup_felt = followup_felt,
       original_followup_ordinal = followup_ordinal
 WHERE state = 'verified' AND original_followup_felt IS NULL;
