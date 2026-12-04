-- P12: apply this to an already-initialized P11 database; safe to run once.
SELECT pg_create_physical_replication_slot('replica')
WHERE NOT EXISTS (SELECT 1 FROM pg_replication_slots WHERE slot_name = 'replica');
