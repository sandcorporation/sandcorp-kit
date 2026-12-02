-- 수강생 메일(읽기 스코프 student.read_contact) — 예약 확정 메일의 받는이.
ALTER TABLE booking_student ADD COLUMN email VARCHAR(254) DEFAULT '' NOT NULL;
