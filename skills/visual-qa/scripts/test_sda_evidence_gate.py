"""Adversarial tests: green screenshot tests cannot impersonate client acceptance."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from sda_evidence_gate import check, RUBRIC

class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.shots = {}
        self.audits = []
        for name in ["card"]:
            for size in ["mobile","tablet","desktop"]:
                img = name+"_"+size+".png"
                raw=("screenshot:"+img).encode()
                (self.root/img).write_bytes(raw)
                self.shots[img]=hashlib.sha256(raw).hexdigest()
                self.audits.append({"name":name,"label":size,"shot":img,
                                    "status":200,"brokenImages":0,
                                    "overflowing":[],"errors":[]})
        self.dump_audit()
        self.doc={"schema_version":1,"expected_pages":["card"],
                  "audit":{"file":"audit.json","sha256":self.hash("audit.json")},
                  "screenshots":self.shots}
        self.manifest=self.root/"manifest.json"
        self.save()
    def hash(self, f):
        return hashlib.sha256((self.root/f).read_bytes()).hexdigest()
    def dump_audit(self):
        (self.root/"audit.json").write_text(json.dumps(self.audits))
    def save(self):
        self.manifest.write_text(json.dumps(self.doc))
    def release_fields(self):
        frames=[]
        for s in [0,5,10,15,20,30,45,55,59]:
            name="frame_"+str(s)+".png"
            (self.root/name).write_bytes(("frame:"+str(s)).encode())
            frames.append({"second":s,"file":name,"sha256":self.hash(name)})
        (self.root/"master.mp4").write_bytes(b"fake synthetic master for test only")
        master=self.hash("master.mp4")
        scores={k:v for k,v in RUBRIC.items()}
        self.doc.update({
            "film":{"file":"master.mp4","sha256":master,"frames":frames},
            "reviews":{
                "sda":{"reviewer":"design-tester","findings":["critique recorded"],"scores":scores},
                "independent_challenger":{"reviewer":"different-reviewer","findings":["separate critique"],"scores":scores},
            },
            "acceptance":{k:True for k in [
                "creative_direction_approved","brand_rights_verified","claims_verified",
                "audio_rights_verified","caption_alignment_verified","actual_full_playback_verified"]},
            "approved_baseline_sha256":"a"*64,"comparison_report_sha256":"b"*64,
            "founder_approval":{"master_sha256":master,"approver":"fixture","approved_at":"test-only"},
            "iteration_count":1,
        })
        self.save()
    def test_complete_capture_passes_technical_only(self):
        self.assertEqual(check(self.manifest),[])
        self.assertTrue(check(self.manifest, release=True))
    def test_missing_tablet_blocks(self):
        self.audits=[x for x in self.audits if x["label"]!="tablet"]
        self.dump_audit();self.doc["audit"]["sha256"]=self.hash("audit.json");self.save()
        self.assertIn("missing viewports",str(check(self.manifest)))
    def test_mutated_screenshot_blocks(self):
        (self.root/"card_mobile.png").write_text("changed")
        self.assertIn("SHA256 mismatch",str(check(self.manifest)))
    def test_real_console_failure_blocks(self):
        self.audits[0]["errors"]=["resource returned 404"]
        self.dump_audit();self.doc["audit"]["sha256"]=self.hash("audit.json");self.save()
        self.assertIn("browser errors",str(check(self.manifest)))
    def test_manual_review_and_founder_required(self):
        self.release_fields()
        self.doc["founder_approval"]={};self.save()
        self.assertIn("founder approval",str(check(self.manifest,True)))
    def test_low_visual_quality_rejected_despite_technical_pass(self):
        self.release_fields()
        self.doc["reviews"]["sda"]["scores"]["art_direction_originality"]=4
        self.save()
        self.assertIn("score",str(check(self.manifest,True)))
    def test_same_reviewer_not_independent(self):
        self.release_fields()
        self.doc["reviews"]["independent_challenger"]["reviewer"]="design-tester"
        self.save()
        self.assertIn("independent challenger",str(check(self.manifest,True)))
    def test_complete_synthetic_release_fixture(self):
        self.release_fields()
        self.assertEqual(check(self.manifest, True),[])
    def test_four_iterations_block(self):
        self.release_fields();self.doc["iteration_count"]=4;self.save()
        self.assertIn("three",str(check(self.manifest,True)))

if __name__=="__main__":
    unittest.main()
