-- FallGuard database schema v1 (PostgreSQL 16)
-- GENERATED from src/fallguard/db/schema.py: do not edit by hand.
-- Regenerate with:  fallguard db schema > db/schema.sql
-- Docker loads this file the first time the database volume is created.

CREATE TABLE IF NOT EXISTS cameras (
	camera_id VARCHAR(128) NOT NULL, 
	name VARCHAR(256), 
	location VARCHAR(256), 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_cameras PRIMARY KEY (camera_id)
);

COMMENT ON TABLE cameras IS 'Video sources that produce events.';

COMMENT ON COLUMN cameras.camera_id IS 'Stable id such as CAM-LIVE-01';

COMMENT ON COLUMN cameras.name IS 'Human readable name';

COMMENT ON COLUMN cameras.location IS 'Room or area the camera watches';

CREATE TABLE IF NOT EXISTS persons (
	person_id VARCHAR(128) NOT NULL, 
	display_name VARCHAR(256), 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_persons PRIMARY KEY (person_id)
);

COMMENT ON TABLE persons IS 'Monitored people (pseudonymous ids; no biometric data).';

COMMENT ON COLUMN persons.person_id IS 'Monitored person identifier';

CREATE TABLE IF NOT EXISTS schema_migrations (
	version INTEGER NOT NULL, 
	name VARCHAR(128) NOT NULL, 
	applied_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_schema_migrations PRIMARY KEY (version)
);

COMMENT ON TABLE schema_migrations IS 'Schema versions that were applied to this database.';

CREATE TABLE IF NOT EXISTS events (
	event_id VARCHAR(128) NOT NULL, 
	camera_id VARCHAR(128), 
	person_id VARCHAR(128), 
	state VARCHAR(32) NOT NULL, 
	risk_level VARCHAR(16) NOT NULL, 
	risk_score FLOAT, 
	fall_probability FLOAT DEFAULT '0' NOT NULL, 
	timestamp_ms BIGINT DEFAULT '0' NOT NULL, 
	source VARCHAR(256), 
	inactive_seconds FLOAT DEFAULT '0' NOT NULL, 
	self_recovery BOOLEAN DEFAULT false NOT NULL, 
	evidence JSONB NOT NULL, 
	details JSONB NOT NULL, 
	snapshot_path TEXT, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_events PRIMARY KEY (event_id), 
	CONSTRAINT ck_events_state_valid CHECK (state IN ('NORMAL', 'POSSIBLE_FALL', 'VERIFYING', 'CONFIRMED_FALL', 'RECOVERED')), 
	CONSTRAINT ck_events_risk_level_valid CHECK (risk_level IN ('LOW', 'MEDIUM', 'HIGH')), 
	CONSTRAINT fk_events_camera_id_cameras FOREIGN KEY(camera_id) REFERENCES cameras (camera_id) ON DELETE SET NULL, 
	CONSTRAINT fk_events_person_id_persons FOREIGN KEY(person_id) REFERENCES persons (person_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS ix_events_camera_id ON events (camera_id);

CREATE INDEX IF NOT EXISTS ix_events_created_at ON events (created_at);

CREATE INDEX IF NOT EXISTS ix_events_risk_created ON events (risk_level, created_at);

CREATE INDEX IF NOT EXISTS ix_events_state ON events (state);

COMMENT ON TABLE events IS 'One row per fall alert. The pipeline updates it as the verification state changes.';

COMMENT ON COLUMN events.event_id IS 'e.g. FALL-0000000002467-8310D414';

COMMENT ON COLUMN events.state IS 'Verification state when last updated';

COMMENT ON COLUMN events.risk_level IS 'State-derived level LOW/MEDIUM/HIGH';

COMMENT ON COLUMN events.risk_score IS '0-100 evidence score at the last update';

COMMENT ON COLUMN events.fall_probability IS 'Smoothed fall probability when the event was recorded';

COMMENT ON COLUMN events.timestamp_ms IS 'Position in the source stream or video, in milliseconds';

COMMENT ON COLUMN events.source IS 'file:..., camera:0, skeleton-api, an uploaded file name';

COMMENT ON COLUMN events.self_recovery IS 'The person stood up on their own';

COMMENT ON COLUMN events.evidence IS 'List of evidence sentences';

COMMENT ON COLUMN events.details IS 'Everything else the pipeline produced: risk_factors, explanation, activity, ...';

COMMENT ON COLUMN events.snapshot_path IS 'Evidence image under runtime/results';

COMMENT ON COLUMN events.created_at IS 'When the event was first stored (alert time)';

CREATE TABLE IF NOT EXISTS calls (
	call_id VARCHAR(64) NOT NULL, 
	event_id VARCHAR(128) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	caller VARCHAR(64), 
	created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
	answered_at TIMESTAMP WITH TIME ZONE, 
	ended_at TIMESTAMP WITH TIME ZONE, 
	duration_seconds FLOAT, 
	end_reason VARCHAR(64), 
	media_connected BOOLEAN DEFAULT false NOT NULL, 
	CONSTRAINT pk_calls PRIMARY KEY (call_id), 
	CONSTRAINT ck_calls_status_valid CHECK (status IN ('RINGING', 'ACTIVE', 'ENDED', 'DECLINED', 'MISSED', 'CANCELLED', 'FAILED')), 
	CONSTRAINT fk_calls_event_id_events FOREIGN KEY(event_id) REFERENCES events (event_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_calls_created_at ON calls (created_at);

CREATE INDEX IF NOT EXISTS ix_calls_event_id ON calls (event_id);

COMMENT ON TABLE calls IS 'Audit trail of video calls placed for an alert (no media is ever stored).';

CREATE TABLE IF NOT EXISTS escalation_log (
	id SERIAL NOT NULL, 
	event_id VARCHAR(128) NOT NULL, 
	step INTEGER NOT NULL, 
	target VARCHAR(16), 
	sent_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_escalation_log PRIMARY KEY (id), 
	CONSTRAINT fk_escalation_log_event_id_events FOREIGN KEY(event_id) REFERENCES events (event_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_escalation_log_event_id ON escalation_log (event_id);

COMMENT ON TABLE escalation_log IS 'Every reminder that was sent for an unacknowledged alert.';

COMMENT ON COLUMN escalation_log.step IS '1-based position in the escalation policy';

COMMENT ON COLUMN escalation_log.target IS 'primary / secondary / all';

CREATE TABLE IF NOT EXISTS event_acknowledgements (
	event_id VARCHAR(128) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	acknowledged_by VARCHAR(128), 
	acknowledged_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_event_acknowledgements PRIMARY KEY (event_id), 
	CONSTRAINT ck_event_acknowledgements_status_valid CHECK (status IN ('acknowledged', 'false_alarm', 'recovered')), 
	CONSTRAINT fk_event_acknowledgements_event_id_events FOREIGN KEY(event_id) REFERENCES events (event_id) ON DELETE CASCADE
);

COMMENT ON TABLE event_acknowledgements IS 'Who handled an alert and how. At most one row per event: the first response wins.';

CREATE TABLE IF NOT EXISTS event_feedback (
	id SERIAL NOT NULL, 
	event_id VARCHAR(128) NOT NULL, 
	label VARCHAR(16) NOT NULL, 
	notes TEXT, 
	reviewer VARCHAR(128), 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_event_feedback PRIMARY KEY (id), 
	CONSTRAINT ck_event_feedback_label_valid CHECK (label IN ('true_fall', 'false_alarm', 'uncertain')), 
	CONSTRAINT fk_event_feedback_event_id_events FOREIGN KEY(event_id) REFERENCES events (event_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_event_feedback_event_id ON event_feedback (event_id);

COMMENT ON TABLE event_feedback IS 'Reviewer verdicts (true fall / false alarm / uncertain). History is kept; the latest wins.';

CREATE TABLE IF NOT EXISTS event_samples (
	event_id VARCHAR(128) NOT NULL, 
	t_ms BIGINT NOT NULL, 
	sampled_at TIMESTAMP WITH TIME ZONE, 
	fall_probability FLOAT, 
	smoothed_probability FLOAT, 
	posture VARCHAR(16), 
	activity VARCHAR(24), 
	activity_probability FLOAT, 
	pose_motion FLOAT, 
	risk_score FLOAT, 
	state VARCHAR(32), 
	pose_quality FLOAT, 
	CONSTRAINT pk_event_samples PRIMARY KEY (event_id, t_ms), 
	CONSTRAINT fk_event_samples_event_id_events FOREIGN KEY(event_id) REFERENCES events (event_id) ON DELETE CASCADE
);

COMMENT ON TABLE event_samples IS 'Telemetry before and after a fall. Answers ''was the person moving before the fall?''.';

COMMENT ON COLUMN event_samples.t_ms IS 'Stream position of the sample';

COMMENT ON COLUMN event_samples.sampled_at IS 'Wall-clock time of the sample';

COMMENT ON COLUMN event_samples.pose_motion IS 'Median landmark displacement since the previous sample';

COMMENT ON COLUMN event_samples.pose_quality IS 'Fraction of the 33 landmarks that were valid';

INSERT INTO schema_migrations (version, name) VALUES (1, 'normalised schema') ON CONFLICT DO NOTHING;

CREATE OR REPLACE VIEW v_event_overview AS
SELECT e.event_id,
       e.created_at,
       e.camera_id,
       e.person_id,
       e.state,
       e.risk_level,
       e.risk_score,
       e.fall_probability,
       a.status                                             AS ack_status,
       a.acknowledged_by,
       a.acknowledged_at,
       EXTRACT(EPOCH FROM (a.acknowledged_at - e.created_at)) AS response_seconds,
       (SELECT f.label FROM event_feedback f
         WHERE f.event_id = e.event_id ORDER BY f.id DESC LIMIT 1) AS verdict,
       COALESCE((SELECT MAX(l.step) FROM escalation_log l
                  WHERE l.event_id = e.event_id), 0)        AS escalation_level,
       (SELECT COUNT(*) FROM calls c WHERE c.event_id = e.event_id) AS calls_placed
  FROM events e
  LEFT JOIN event_acknowledgements a USING (event_id);

COMMENT ON VIEW v_event_overview IS
  'One row per event with its acknowledgement, latest reviewer verdict, escalation level and calls.';

CREATE OR REPLACE VIEW v_unacknowledged_events AS
SELECT * FROM v_event_overview
 WHERE ack_status IS NULL AND state = 'CONFIRMED_FALL'
 ORDER BY created_at DESC;

COMMENT ON VIEW v_unacknowledged_events IS
  'Confirmed falls that nobody has handled yet.';

CREATE OR REPLACE VIEW v_daily_summary AS
SELECT date_trunc('day', created_at)                          AS day,
       COUNT(*)                                               AS events,
       COUNT(*) FILTER (WHERE risk_level = 'HIGH')            AS high_risk,
       COUNT(*) FILTER (WHERE ack_status IS NULL)             AS unacknowledged,
       COUNT(*) FILTER (WHERE verdict = 'false_alarm')        AS false_alarms,
       ROUND(AVG(response_seconds)::numeric, 1)               AS avg_response_seconds
  FROM v_event_overview
 GROUP BY 1
 ORDER BY 1 DESC;

COMMENT ON VIEW v_daily_summary IS 'Per-day counts for dashboards and reports.';
