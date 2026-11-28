"""Invariantes del guion: evita doble inicio y mantiene limites en las fronteras."""
import unittest
from ensayo_escalonado import EVENTS,capacity_at

class Tests(unittest.TestCase):
    def test_no_overlap_or_unmatched_departures(self):
        active=set();last=-1
        for minute,kind,box in EVENTS:
            self.assertGreaterEqual(minute,last);last=minute
            self.assertLess(minute,120)
            if kind=='start':
                self.assertNotIn(box,active);active.add(box)
            else:
                self.assertIn(box,active);active.remove(box)
        self.assertFalse(active)

    def test_capacity_switch_boundaries(self):
        self.assertEqual([capacity_at(s) for s in (0,2399.999,2400,4799.999,4800,7199.999)],
                         [30,30,20,20,40,40])

    def test_first_entries_are_staggered(self):
        first={}
        for minute,kind,box in EVENTS:
            if kind=='start':first.setdefault(box,minute)
        self.assertEqual(len(first),4)
        self.assertEqual(len(set(first.values())),4)
