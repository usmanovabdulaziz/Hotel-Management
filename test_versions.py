import unittest
from hotel_booking.reservations.versions import VersionVectorService, VectorRelation, compare_vectors, InvalidVersion

class VersionVectorTests(unittest.TestCase):
    def setUp(self): self.service=VersionVectorService()
    def test_equal_vectors_accept_and_increment_writer(self):
        result=self.service.apply("",{"phone":1,"desk":0},"late checkout","phone",{"phone":1,"desk":0})
        self.assertEqual(result.outcome,"Applied"); self.assertEqual(result.version,{"phone":2,"desk":0})
    def test_older_vector_is_rejected(self):
        result=self.service.apply("current",{"phone":2},"stale","phone",{"phone":1})
        self.assertEqual(result.outcome,"VersionStale")
    def test_retry_with_same_text_is_idempotently_applied(self):
        result=self.service.apply("same",{"phone":2},"same","phone",{"phone":1})
        self.assertEqual(result.outcome,"Applied"); self.assertEqual(result.version,{"phone":2})
    def test_newer_vector_merges_and_increments(self):
        result=self.service.apply("old",{"phone":1,"desk":1},"new","phone",{"phone":1,"desk":2})
        self.assertEqual(result.version,{"phone":2,"desk":2})
    def test_concurrent_divergence_is_a_clash(self):
        self.assertEqual(compare_vectors({"phone":2,"desk":1},{"phone":1,"desk":2}),VectorRelation.CLASH)
        result=self.service.apply("desk edit",{"phone":2,"desk":1},"phone edit","phone",{"phone":1,"desk":2})
        self.assertEqual(result.outcome,"EditClash")
    def test_machine_cannot_claim_future_own_counter(self):
        with self.assertRaises(InvalidVersion): self.service.apply("",{"phone":1},"bad","phone",{"phone":2})
