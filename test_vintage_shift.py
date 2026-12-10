from datetime import date, datetime, timedelta, timezone
from statistics import mean
import unittest
from zoneinfo import ZoneInfo

import vintage_shift as s
from station_workbench import STYLE

class VintageEvidence(unittest.TestCase):
    def test_explicit_independent_arithmetic(self):
        a,b,c,d,e,f=s.compare(s.controlled(),{})['sites']
        # Independently set out every synthetic hour, compare direct sums and residuals.
        offsets=(0,2)
        early=[101+4*h+(10 if weekday<5 else 0) for weekday in range(7) for h in range(24)]
        expected=sum(early)
        later=[((v-1)*13//10+(v+1)*13//10)/2 for v in early]
        bad_errors=[abs((v-1+k)*13//10-v) for v in early for k in offsets]
        self.assertEqual(a['evidence']['anchor_sum'],expected)
        self.assertEqual(a['evidence']['historical_residual_radius'],1)
        self.assertEqual(a['evidence']['covered'],336)
        self.assertEqual(a['evidence']['heldout_mae_weekday_hour'],1)
        self.assertEqual(b['evidence']['heldout_stratum_median_sum'],sum(later))
        self.assertAlmostEqual(b['evidence']['clock_profile_change_pct'],100*(sum(later)-expected)/expected)
        self.assertAlmostEqual(b['evidence']['heldout_mae_weekday_hour'],mean(bad_errors))
        self.assertEqual(b['evidence']['covered'],0)
        self.assertEqual(c['heldout'],0)
        self.assertIsNone(c['evidence'])
        self.assertEqual(a['evidence']['share_redistribution_pct'],0)
        self.assertFalse(a['evidence']['redistribution_review'])
        self.assertTrue(b['evidence']['level_review'])
        self.assertFalse(b['evidence']['redistribution_review'])
        self.assertEqual(d['evidence']['clock_profile_change_pct'],0)
        self.assertFalse(d['evidence']['level_review'])
        self.assertTrue(d['evidence']['redistribution_review'])
        self.assertAlmostEqual(d['evidence']['share_redistribution_pct'],100*8*7*100/expected)
        self.assertEqual((e['eligible_strata'],f['eligible_strata']),(120,126))
        self.assertEqual(e['admission']['weekday_gaps'],['Saturday','Sunday'])
        self.assertEqual(f['admission']['daypart_gaps'],['00:00–05:59'])
        self.assertFalse(e['admission']['admitted'])
        self.assertFalse(f['admission']['admitted'])
        self.assertIsNone(e['evidence'])
        self.assertIsNone(f['evidence'])
        self.assertTrue(a['admission']['admitted'])
        self.assertTrue(d['admission']['admitted'])

    def test_missing_same_weekday_at_month_boundary(self):
        a,b=s.controlled()
        start=datetime(2024,10,26,tzinfo=timezone.utc)
        def days(begin,count):
            return {begin+timedelta(hours=i):(i+1,'observed') for i in range(count*24)}
        a=(a[0],a[1],{'Study-A':days(start,6)})
        b=(b[0],b[1],{'Study-A':days(start+timedelta(days=6),1)})
        row=s.compare((a,b),{})['sites'][0]
        self.assertEqual((row['earlier_hours'],row['later_hours'],row['matched_weekday_hour_keys']),(144,24,0))
        self.assertIsNone(row['evidence'])

    def test_weekday_table_has_textual_scope_and_exact_abstention(self):
        a,b=s.controlled()
        start=datetime(2024,10,26,tzinfo=timezone.utc)
        def window(offset,count):
            return {start+timedelta(hours=offset*24+i):(1,'observed') for i in range(count*24)}
        report=s.compare(((a[0],a[1],{'Study-A':window(0,6)}),(b[0],b[1],{'Study-A':window(6,1)})),{})
        row=report['sites'][0]
        friday=row['weekday_support'][4]
        self.assertEqual(friday,dict(weekday='Friday',earlier=0,later=1,paired=0,qualified=0))
        self.assertTrue(all(item['paired']==0 for item in row['weekday_support']))
        self.assertEqual(row['earlier_absent_dates'],0)
        doc=s.page(report,STYLE)
        self.assertIn('<th scope="row">Friday</th><td>0</td><td>1</td><td>0</td><td>0</td>',doc)
        self.assertIn('Why this result was withheld',doc)
        self.assertIn('working controlled benchmark',s.page(None,STYLE,error='No cache'))

    def test_range_threshold_and_bookmark_exactness(self):
        a=s.compare(s.controlled(),{})
        b=s.compare(s.controlled(),{'threshold':'30'})
        self.assertIn('met the selected',a['sites'][1]['notice'])
        self.assertIn('did not meet',b['sites'][1]['notice'])
        self.assertNotEqual(s.fingerprint(a),s.fingerprint(b))
        self.assertIn('pin='+s.fingerprint(a),s.page(a,STYLE))
        for bad in ({'threshold':'100'},{'threshold':'20.5'},{'end1':'2025-02-03'},{'start2':'2025-02-02'}):
            with self.subTest(bad=bad),self.assertRaises(ValueError): s.compare(s.controlled(),bad)

    def test_clock_mismatch_abstains_without_join(self):
        a,b=s.controlled()
        metas={**b[1],'Study-B':{**b[1]['Study-B'],'timezone':'America/Chicago'}}
        r=s.compare((a,(b[0],metas,b[2])),{'start2':'2025-02-03'})
        self.assertEqual(r['incompatible'],['Study-B'])
        self.assertNotIn('Study-B',[row['station'] for row in r['sites']])

    def test_fall_back_two_hours_both_withheld_and_missing_not_zero(self):
        zone=ZoneInfo('America/New_York')
        t=datetime(2024,11,3,1,tzinfo=zone)
        rows={t.replace(fold=fold).astimezone(timezone.utc):(20,'observed') for fold in (0,1)}
        rows[t.replace(hour=2).astimezone(timezone.utc)]=(None,'missing')
        rows[t.replace(hour=3).astimezone(timezone.utc)]=(0,'observed')
        d=date(2024,11,3)
        profile,dates,skips=s.site_profile(rows,{'timezone':zone.key},d,d)
        self.assertEqual(dict(skips),{'ambiguous':2,'missing':1})
        self.assertEqual(dict(profile),{(6,3):[(d,0)]})
        self.assertEqual(dates[d],4)

    def test_later_input_cannot_change_baseline_or_calibration(self):
        a,b=s.controlled()
        perturbed={k:{t:(v+999,st) for t,(v,st) in vmap.items()} for k,vmap in b[2].items()}
        base=s.compare((a,b),{})['sites'][0]['evidence']
        changed=s.compare((a,(b[0],b[1],perturbed)),{})['sites'][0]['evidence']
        self.assertEqual([base[k] for k in ('anchor_sum','cal_count','historical_residual_radius')],
                         [changed[k] for k in ('anchor_sum','cal_count','historical_residual_radius')])
        self.assertNotEqual(base['heldout_stratum_median_sum'],changed['heldout_stratum_median_sum'])

if __name__=='__main__': unittest.main()
