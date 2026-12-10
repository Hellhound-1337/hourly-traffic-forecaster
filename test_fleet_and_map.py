import datetime as dt
import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

import fleet_validation as fleet
import station_map
import station_workbench as workbench


class GeometryAdmission(unittest.TestCase):
    def test_reviewed_exact_period_and_station_only(self):
        out=station_map.reviewed({'id':'nyc-dot','raw_sha256':fleet.LATER_SHA},
                                 {'38108-71036-EB':{'label':'known'},
                                  '38108-91041-NB':{'label':'different request'}})
        self.assertEqual(out['coverage'],1)
        self.assertEqual(out['unmapped'],1)
        self.assertEqual(out['reviewed_period'],'2024-11')
        self.assertEqual(out['points'][0]['label'],'known')
        self.assertEqual(out['source_reference'],'7381cf92dd01eaf49863aae2ca9acf7f7f6c86a9533eea5ae3c0c39cbe325624')
        unavailable=station_map.reviewed({'id':'nyc-dot','raw_sha256':'f'*64},{'38108-71036-EB':{'label':'unknown'}})
        self.assertFalse(unavailable['points'])

    def test_bad_declared_coordinates_or_modified_provider_reference(self):
        for coord in (None,True,'90',float('nan'),240):
            with self.subTest(coord=coord),self.assertRaises(ValueError):
                station_map.declared(1,coord)
        good=station_map.declared(40,-73)
        self.assertEqual((good['x'],good['y']),(-73,40))
        with TemporaryDirectory() as d:
            ref=Path(d)/'reference';ref.mkdir()
            (ref/'NYC-station-points-review.json').write_text('{}')
            with patch.object(station_map,'__file__',str(Path(d)/'s.py')):
                out=station_map.reviewed({'id':'nyc-dot','raw_sha256':fleet.LATER_SHA},{'38108-71036-EB':{'label':'not pinned'}})
                self.assertEqual(out['coverage'],0)


class WarningCausality(unittest.TestCase):
    def test_threshold_requires_two_segments_and_paired_support(self):
        samples=[{'site':f'1-{10+i%2}-EB','utc':f'2024-01-0{i%4+1}T18:00:00+00:00','score':float(i)} for i in range(9)]
        self.assertEqual(fleet.threshold(samples),8)
        collapsed=[{**x,'site':'1-10-WB'} for x in samples]
        self.assertIsNone(fleet.threshold(collapsed))
        self.assertIsNone(fleet.threshold(samples[:8]))

    def test_station_dates_and_segments_cannot_leak(self):
        earlier=({'id':'nyc-dot','raw_sha256':fleet.EARLIER_SHA},{},
                 {'1-10-EB':{dt.datetime(2024,1,1):None}})
        same=({'id':'nyc-dot','raw_sha256':fleet.LATER_SHA},{},
              {'1-10-WB':{dt.datetime(2024,1,2):None}})
        overlap=({'id':'nyc-dot','raw_sha256':fleet.LATER_SHA},{},
                 {'1-12-WB':{dt.datetime(2024,1,1):None}})
        with self.assertRaisesRegex(ValueError,'not used for reference'):
            fleet.validate(earlier,same,('1-10-EB',),('1-10-WB',),1,0)
        with self.assertRaisesRegex(ValueError,'chronologically precede'):
            fleet.validate(earlier,overlap,('1-10-EB',),('1-12-WB',),1,0)

    def test_horizon_warning_score_does_not_see_target_outcome(self):
        raw,meta=workbench.fixture()
        inp=workbench.bundle(raw,'fictional','2025-11-20',meta)
        station=inp[2]['harbor']
        late_dt=max(station)-dt.timedelta(hours=20)
        before=workbench.run(inp,site_ids=['harbor'],horizons=(12,24))['stations']['harbor']
        shifted={**inp[2], 'harbor':{**station,late_dt:(999_997,'observed')}}
        after=workbench.run((inp[0],inp[1],shifted),site_ids=['harbor'],horizons=(12,24))['stations']['harbor']
        for h in ('12','24'):
            q=lambda z:next(x for x in z[h]['time_series'] if x['utc']==late_dt.isoformat())
            b,c=q(before),q(after)
            self.assertIsNotNone(b['prior_residual_shift_score'])
            self.assertEqual(b['prior_residual_shift_score'],c['prior_residual_shift_score'])
            self.assertEqual(b['rolling_band'],c['rolling_band'])
            self.assertEqual(b['point'],c['point'])
            self.assertNotEqual(b['actual'],c['actual'])
        self.assertIsNone(workbench.run(inp,site_ids=['harbor'],horizons=(24,),delay=1)['stations']['harbor']['24']['rolling_band']['coverage'])


if __name__=='__main__':
    unittest.main()
