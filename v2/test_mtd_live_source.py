import json
from datetime import datetime, timezone
from io import BytesIO
import unittest

from lane2_mtd_shared_source import ENDPOINT, VP_EVENT_TYPE, read_shared_bookings

CUTOFF = datetime(2026,11,22,23,tzinfo=timezone.utc)


class Body(BytesIO):
    def geturl(self):
        return ENDPOINT


class SourceTests(unittest.TestCase):
    def test_missing_config_preserves_existing_rule_path(self):
        result=read_shared_bookings([{"id":"legacy"}],CUTOFF,None,environment={})
        self.assertEqual(result.resolve({"id":"legacy"}),(None,None))

    def test_exact_mtd_candidate_receives_the_original_booking_clock(self):
        meeting={"id":"acti_shared","lead_id":"lead_shared","date_created":"2026-11-22T21:00:10Z",
                 "starts_at":"2026-12-01T20:00:00Z","status":"upcoming",
                 "provider_calendar_type":"google","provider_calendar_event_id":"test-google-id"}
        env={"LANE2_SHARED_SNAPSHOT_READ_TOKEN":"test","LANE2_SHARED_VP_ACTIVATED_AT":"2026-11-22T20:00:00Z",
             "LANE2_SHARED_COMPANY_ID":"co","LANE2_SHARED_CLOSE_ORGANIZATION_ID":"org"}
        def source(request,timeout):
            join=json.loads(request.data)["close_rows"]
            self.assertEqual(len(join),1)
            self.assertEqual(join[0]["offer_bucket"],"Vendingpreneurs (VP)")
            return Body(json.dumps({"schema_version":"lane2.calendly_attribution_snapshot.v1","complete":True,
             "company_id":"co","close_organization_id":"org","covered_event_types":[VP_EVENT_TYPE],
             "cutoff_at":CUTOFF.isoformat(),"occurrences":[{"preview":{
                "schema_version":"lane2.booking_evidence.preview.v1","decision":"verified","status":"active",
                "booking_id":"pilot","original_booking_id":"pilot","close_lead_id":meeting["lead_id"],
                "close_meeting_id":meeting["id"],"scheduled_at":meeting["starts_at"],"original_booked_at":"2026-11-22T21:00:00Z",
                "attribution_source":"calendly_utm","offer":"Vendingpreneurs (VP)",
                "original_setter_name":"Vince Bartolini","original_setter_id":"user_setter"}}]}).encode())
        evidence=read_shared_bookings([meeting],CUTOFF,lambda _:{"business_line":"Vendingpreneurs (VP)"},
                                      environment=env,open_url=source)
        row,hold=evidence.resolve(meeting)
        self.assertIsNone(hold)
        self.assertEqual(row["original_booked_at"],"2026-11-22T21:00:00Z")
        self.assertEqual(evidence.resolve({"id":"existing_title_meeting"}),(None,None))
