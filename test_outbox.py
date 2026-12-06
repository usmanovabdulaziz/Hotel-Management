import unittest
from datetime import date
from hotel_booking.notifications import Confirmation
from hotel_booking.notifications.broker import RedisStreamBroker

class FakeRedis:
    def __init__(self): self.entries=[]; self.acks=[]; self.groups=[]
    def xgroup_create(self,*args,**kwargs): self.groups.append((args,kwargs))
    def xadd(self,stream,fields):
        mid=f"{len(self.entries)}-0"; self.entries.append((stream,mid,fields)); return mid
    def xreadgroup(self,group,consumer,streams,count,block):
        return [(next(iter(streams)),[(mid,fields) for _s,mid,fields in self.entries])]
    def xack(self,stream,group,message_id): self.acks.append((stream,group,message_id))

class OutboxBrokerTests(unittest.TestCase):
    def setUp(self):
        self.redis=FakeRedis(); self.broker=RedisStreamBroker(self.redis)
        self.message=Confirmation("R101","maya@example.com","R7",date(2026,11,12),date(2026,11,14))
    def test_creates_consumer_group(self):
        self.assertEqual(self.redis.groups[0][0],("hotel:confirmations","email-workers"))
    def test_publish_adds_stream_message(self):
        message_id=self.broker.publish(self.message)
        self.assertEqual(message_id,"0-0")
        self.assertEqual(len(self.redis.entries),1)
    def test_stream_payload_round_trips(self):
        self.broker.publish(self.message)
        payload=self.redis.entries[0][2]["payload"]
        self.assertEqual(RedisStreamBroker.decode(payload),self.message)
    def test_acknowledges_processed_message(self):
        self.broker.acknowledge("0-0")
        self.assertEqual(self.redis.acks,[ ("hotel:confirmations","email-workers","0-0") ])
