from datetime import datetime
import random, unittest
from fractions import Fraction
import historical_controls as m

class Feedback(unittest.TestCase):
 def test_seeded_suffix_cannot_change_unrevealed_feedback(self):
    rng=random.Random(100791)
    vals=[50+i%24+rng.randrange(0,8) for i in range(49*24)]
    start=m.TRAIN+m.CAL
    varied=vals[:];varied[start:]=[x+250 for x in varied[start:]]
    a=m.analyze(vals,datetime(2016,12,19),48,"weekly-naive","both")
    b=m.analyze(varied,datetime(2016,12,19),48,"weekly-naive","both")
    self.assertEqual(a["chronology"]["calibration_labels_eligible_at_first_origin"],288)
    self.assertEqual(a["holdout"][0]["point_predictions"],b["holdout"][0]["point_predictions"])
    for i,(x,y) in enumerate(zip(a["holdout"],b["holdout"])):
      self.assertEqual(x["score_feedback_last_available_offset"],start+i-49)
      if i<49:
       self.assertEqual(x["band_half_widths"],y["band_half_widths"])
       self.assertEqual(x["diagnostic_warning"],y["diagnostic_warning"])
    self.assertTrue(any(x["band_half_widths"]["rolling72"] != y["band_half_widths"]["rolling72"] for x,y in zip(a["holdout"][49:72],b["holdout"][49:72])))
 def test_shift_exact_threshold_and_refusal(self):
    n=m.SHIFT_N
    a=m.retrospective_shift([100]*n+[115]*n,n)
    self.assertEqual(a["status"],"descriptive_shift");self.assertEqual(Fraction(a["relative_change_exact"]),Fraction(3,20))
    self.assertEqual(m.retrospective_shift([0]*n+[100]*n,n)["status"],"insufficient_support")
