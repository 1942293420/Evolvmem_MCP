ALTER TABLE experience_notes
    DROP CONSTRAINT experience_notes_category_check,
    ADD CONSTRAINT experience_notes_category_check
    CHECK (category IN ('前端经验', '业务经验', '系统环境经验', '数据经验'));

ALTER TABLE experience_proposals
    DROP CONSTRAINT experience_proposals_category_check,
    ADD CONSTRAINT experience_proposals_category_check
    CHECK (category IN ('前端经验', '业务经验', '系统环境经验', '数据经验'));

ALTER TABLE track_calibration_snapshots
    DROP CONSTRAINT track_calibration_snapshots_category_check,
    ADD CONSTRAINT track_calibration_snapshots_category_check
    CHECK (category IN ('前端经验', '业务经验', '系统环境经验', '数据经验'));

ALTER TABLE category_gate_policy
    DROP CONSTRAINT category_gate_policy_category_check,
    ADD CONSTRAINT category_gate_policy_category_check
    CHECK (category IN ('前端经验', '业务经验', '系统环境经验', '数据经验'));
