-- A withdrawn instruction cannot count as independent evidence, even when
-- an older version of the same transcript is encountered again. Store only
-- native event positions. Do not copy withdrawn instructions into this ledger.
CREATE TABLE habit_withdrawals (
    owner_id text NOT NULL,
    project text NOT NULL,
    group_uid text NOT NULL,
    session_id text NOT NULL,
    source_ref text NOT NULL,
    correction_event integer NOT NULL CHECK (correction_event > 0),
    withdrawal_event integer NOT NULL CHECK (withdrawal_event > correction_event),
    PRIMARY KEY (owner_id, project, group_uid, session_id)
);

CREATE OR REPLACE VIEW habit_correction_evidence AS
SELECT h.* FROM habit_observations h
WHERE h.user_quote !~ '(看(看)?(能不能|能否|可不可以|是否)|试试(能否|能不能)).{0,150}(触发词|关键词|关键字|类似.{0,100}(这种|这类|这样的|这些)(词|说法|短语|句式|指令))'
  AND NOT EXISTS (
      SELECT 1 FROM habit_withdrawals w
      WHERE (w.owner_id,w.project,w.group_uid,w.session_id)
          = (h.owner_id,h.project,h.group_uid,h.session_id)
  );

DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_coordinator') THEN
        GRANT SELECT, INSERT ON habit_withdrawals TO evolvmem_experience_coordinator;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_reader') THEN
        REVOKE ALL ON habit_withdrawals FROM evolvmem_experience_reader;
    END IF;
END $$;
