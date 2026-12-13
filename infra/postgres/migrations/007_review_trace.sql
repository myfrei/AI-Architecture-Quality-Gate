-- The API's parent span lives only for the lifetime of the queued payload.
-- Optional for existing jobs and installations without a telemetry exporter.
ALTER TABLE review_input ADD COLUMN traceparent text
    CHECK (traceparent ~ '^00-[0-9a-f]{32}-[0-9a-f]{16}-0[0-3]$'
        AND substr(traceparent, 4, 32) <> repeat('0', 32)
        AND substr(traceparent, 37, 16) <> repeat('0', 16));
