-- Keep original observations for audit; prospective feature discussions cannot support a habit.
CREATE VIEW habit_correction_evidence AS
SELECT h.* FROM habit_observations h
WHERE h.user_quote !~ '(看(看)?(能不能|能否|可不可以|是否)|试试(能否|能不能)).{0,150}(触发词|关键词|关键字|类似.{0,100}(这种|这类|这样的|这些)(词|说法|短语|句式|指令))';

DO $$ BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_coordinator') THEN
        GRANT SELECT ON habit_correction_evidence TO evolvmem_experience_coordinator;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='evolvmem_experience_reader') THEN
        REVOKE ALL ON habit_correction_evidence FROM evolvmem_experience_reader;
    END IF;
END $$;
