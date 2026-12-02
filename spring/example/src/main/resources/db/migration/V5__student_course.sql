-- 수강생의 수업(엑셀 일괄 등록의 「수업」 열)과 연락처 유일(테넌트마다) — upsert 의 key 를 DB 가 지킨다.
ALTER TABLE booking_student ADD COLUMN course_id BIGINT;
ALTER TABLE booking_student ADD CONSTRAINT booking_student_course FOREIGN KEY (course_id) REFERENCES booking_course (id);
ALTER TABLE booking_student ADD CONSTRAINT booking_student_phone UNIQUE (tenant_id, phone);
