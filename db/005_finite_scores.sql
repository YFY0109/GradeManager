-- PostgreSQL 将 NaN 排在 Infinity 之后。历史异常数据应核实后更正，不能自动当作缺考。
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'scores'::regclass AND conname = 'scores_finite') THEN
        ALTER TABLE scores ADD CONSTRAINT scores_finite
            CHECK (score > '-Infinity'::numeric AND score < 'Infinity'::numeric) NOT VALID;
    END IF;
END $$;
ALTER TABLE scores VALIDATE CONSTRAINT scores_finite;
