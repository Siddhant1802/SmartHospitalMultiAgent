-- SHMAS schema. Run this first, then seed_data.sql.
-- WARNING: re-running this file drops and recreates every SHMAS table (all data is lost).

-- CASCADE also drops get_available_doctors/get_available_rooms (they return the table row types);
-- they are recreated below.
DROP TABLE IF EXISTS queue CASCADE;
DROP TABLE IF EXISTS ongoing_cases CASCADE;
DROP TABLE IF EXISTS doctors CASCADE;
DROP TABLE IF EXISTS rooms CASCADE;
DROP TABLE IF EXISTS patient_info CASCADE;
DROP TYPE IF EXISTS room_type CASCADE;
DROP TYPE IF EXISTS comm_type CASCADE;

CREATE TYPE room_type AS ENUM ('Emergency', 'ICU', 'Ward', 'Normal');
CREATE TYPE comm_type AS ENUM ('Phone','Email');

CREATE TABLE patient_info (
    patient_id BIGSERIAL PRIMARY KEY,
    patient_name VARCHAR(100) NOT NULL,
    email VARCHAR(100) UNIQUE NOT NULL,
    phone VARCHAR(20),
	prefered_communication comm_type DEFAULT 'Email',
    gender VARCHAR(10),
	symptoms TEXT,
	symptoms_duration VARCHAR(20),
	treatment TEXT DEFAULT NULL,
    vitals JSONB,
	treatment_completed BOOLEAN DEFAULT FALSE,
	treatment_completion_time TIMESTAMP,
	visit_datetime TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE rooms (
    room_number INT PRIMARY KEY,
    type room_type NOT NULL,
    is_occupied BOOLEAN DEFAULT FALSE,
    occupied_since TIMESTAMP
);

CREATE TABLE doctors (
    doctor_id SERIAL PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    specialist VARCHAR(100),
	is_busy BOOLEAN DEFAULT FALSE,
    busy_from TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    busy_till TIMESTAMP
);

CREATE TABLE ongoing_cases (
    patient_id INT REFERENCES patient_info(patient_id),
	doctor_id INT REFERENCES doctors(doctor_id),
    room_number INT REFERENCES rooms(room_number)
);

CREATE TABLE queue (
	queue_id BIGSERIAL PRIMARY KEY,
	patient_id INT REFERENCES patient_info(patient_id),
	priority_score NUMERIC,
	type_of_room room_type,
	department VARCHAR(100) NOT NULL,
	triage_level INT NOT NULL,
	queued_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE OR REPLACE FUNCTION release_room_and_doctor_status()
RETURNS TRIGGER AS
	$$
	BEGIN
		UPDATE rooms SET is_occupied = FALSE, occupied_since = NULL WHERE room_number = OLD.room_number;
		UPDATE doctors SET is_busy = FALSE, busy_from = NULL, busy_till = NULL WHERE doctor_id = OLD.doctor_id;
		RETURN OLD;
	END;
	$$ LANGUAGE plpgsql;

CREATE OR REPLACE TRIGGER release_case_trigger
	BEFORE DELETE ON ongoing_cases
	FOR EACH ROW
	EXECUTE FUNCTION release_room_and_doctor_status();

-- Admits waiting patients, highest priority first, whenever a doctor in their
-- department and a suitable bed are both free.
CREATE OR REPLACE FUNCTION admit_from_queue()
RETURNS void AS
	$$
	DECLARE
		entry RECORD;
		chosen_doctor INT;
		chosen_room INT;
		bed_priority room_type[];
	BEGIN
		FOR entry IN
			SELECT * FROM queue ORDER BY priority_score DESC, queued_at, queue_id
		LOOP
			-- Keep in step with BedManagerAgent in agents.py.
			bed_priority := CASE
				WHEN entry.triage_level = 5 THEN ARRAY['ICU','Emergency']::room_type[]
				WHEN entry.triage_level IN (3, 4) THEN ARRAY['Ward','Emergency']::room_type[]
				ELSE ARRAY['Normal','Ward','Emergency']::room_type[]
			END;

			SELECT doctor_id INTO chosen_doctor FROM doctors
			WHERE specialist = entry.department AND is_busy = FALSE
			ORDER BY random() LIMIT 1 FOR UPDATE SKIP LOCKED;
			CONTINUE WHEN chosen_doctor IS NULL;

			SELECT room_number INTO chosen_room FROM rooms
			WHERE type = ANY(bed_priority) AND is_occupied = FALSE
			ORDER BY array_position(bed_priority, type), room_number
			LIMIT 1 FOR UPDATE SKIP LOCKED;
			CONTINUE WHEN chosen_room IS NULL;

			UPDATE doctors SET is_busy = TRUE, busy_from = CURRENT_TIMESTAMP,
				busy_till = CURRENT_TIMESTAMP + entry.triage_level * INTERVAL '1 minute'
			WHERE doctor_id = chosen_doctor;
			UPDATE rooms SET is_occupied = TRUE, occupied_since = CURRENT_TIMESTAMP
			WHERE room_number = chosen_room;
			INSERT INTO ongoing_cases(patient_id, doctor_id, room_number)
			VALUES (entry.patient_id, chosen_doctor, chosen_room);
			DELETE FROM queue WHERE queue_id = entry.queue_id;
		END LOOP;
	END;
	$$ LANGUAGE plpgsql;

-- Closes finished cases (which frees their doctor and bed), then admits waiting patients.
CREATE OR REPLACE FUNCTION refresh_data()
RETURNS void AS
	$$
	BEGIN
		-- One refresh at a time, so concurrent visitors cannot process the queue twice.
		PERFORM pg_advisory_xact_lock(741001);

		-- The delete fires release_case_trigger, which frees the doctor and the room.
		WITH finished AS (
			DELETE FROM ongoing_cases oc
			WHERE oc.doctor_id IS NULL OR EXISTS (
				SELECT 1 FROM doctors d
				WHERE d.doctor_id = oc.doctor_id
				AND (d.is_busy = FALSE OR d.busy_till < CURRENT_TIMESTAMP)
			)
			RETURNING oc.patient_id
		)
		UPDATE patient_info SET treatment_completed = TRUE, treatment_completion_time = CURRENT_TIMESTAMP
		WHERE patient_id IN (SELECT patient_id FROM finished);

		-- Clean up anything left claimed by an admission that was interrupted.
		UPDATE doctors SET is_busy = FALSE, busy_till = NULL, busy_from = NULL
		WHERE busy_till < CURRENT_TIMESTAMP;
		UPDATE rooms r SET is_occupied = FALSE, occupied_since = NULL
		WHERE r.is_occupied
		AND (r.occupied_since IS NULL OR r.occupied_since < CURRENT_TIMESTAMP - INTERVAL '1 minute')
		AND NOT EXISTS (SELECT 1 FROM ongoing_cases oc WHERE oc.room_number = r.room_number);

		PERFORM admit_from_queue();
	END;
	$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION get_available_doctors(spclty VARCHAR)
	RETURNS SETOF doctors AS
	$$
	BEGIN
		-- SELECT refresh_data();
		RETURN QUERY SELECT * FROM doctors WHERE specialist = spclty AND is_busy = FALSE;
	END;
	$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION get_available_rooms(ctgry room_type)
	RETURNS SETOF rooms AS
	$$
	BEGIN
		RETURN QUERY SELECT * FROM rooms WHERE rooms.type = ctgry AND is_occupied = FALSE;
	END;
	$$ LANGUAGE plpgsql;

-- Supabase exposes the public schema through its REST API. Enabling RLS without
-- policies blocks that API, while the app (connecting as the table owner) is unaffected.
ALTER TABLE patient_info ENABLE ROW LEVEL SECURITY;
ALTER TABLE rooms ENABLE ROW LEVEL SECURITY;
ALTER TABLE doctors ENABLE ROW LEVEL SECURITY;
ALTER TABLE ongoing_cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE queue ENABLE ROW LEVEL SECURITY;
