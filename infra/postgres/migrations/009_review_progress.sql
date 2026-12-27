-- Public stage names for the current attempt only. No tools, prompts or partial reports.
ALTER TABLE review ADD COLUMN stages text[] NOT NULL DEFAULT '{}'
    CHECK (cardinality(stages) <= 8
       AND array_position(stages, NULL) IS NULL
       AND stages <@ ARRAY['authorize','retrieve','graph','decide','explain','guard']);
GRANT UPDATE (stages) ON review TO archguard_agent;
