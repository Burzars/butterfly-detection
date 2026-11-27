import copy
import tempfile
import unittest
from pathlib import Path
import server

BOX = {'type': 'rectangle', 'data': {'p1': {'x': .1, 'y': .2}, 'p2': {'x': .7, 'y': .8}}}


class AnnotationChecks(unittest.TestCase):
    def setUp(self):
        self.review = next(i['id'] for i in server.DATASET['items'] if i['section'] == '04_review_exam')
        self.training = next(i['id'] for i in server.DATASET['items'] if i['section'] == '01_bbox_training')
        self.a = {'gold_status': 'objects', 'gold_regions': [copy.deepcopy(BOX)],
                  'review_regions': [], 'review_initialized': True, 'review_verdict': 'reject',
                  'review_reasons': ['missing'], 'hint': '', 'note': '', 'complete': True}

    def test_valid_missing_object_keeps_correct_gold(self):
        server.validate_annotation(self.review, self.a)
        self.assertEqual(self.a['gold_regions'], [BOX])

    def test_coordinates_nan_and_inverted_are_rejected(self):
        for v in [float('nan'), -1, 2, True]:
            b = copy.deepcopy(BOX)
            b['data']['p1']['x'] = v
            with self.assertRaises(ValueError):
                server.regions([b])
        b = copy.deepcopy(BOX)
        b['data']['p1']['x'] = .9
        with self.assertRaises(ValueError):
            server.regions([b])

    def test_empty_gold_cannot_have_boxes(self):
        self.a['gold_status'] = 'empty'
        with self.assertRaises(ValueError):
            server.validate_annotation(self.review, self.a)

    def test_review_cannot_be_complete_without_a_prepared_variant(self):
        self.a['review_initialized'] = False
        with self.assertRaises(ValueError):
            server.validate_annotation(self.review, self.a)

    def test_reject_needs_reason_and_actual_difference(self):
        self.a['review_reasons'] = []
        with self.assertRaises(ValueError):
            server.validate_annotation(self.review, self.a)
        self.a['review_reasons'] = ['missing']
        self.a['review_regions'] = [copy.deepcopy(BOX)]
        with self.assertRaises(ValueError):
            server.validate_annotation(self.review, self.a)

    def test_accept_needs_exact_copy_and_no_reasons(self):
        self.a.update(review_verdict='accept', review_reasons=[])
        with self.assertRaises(ValueError):
            server.validate_annotation(self.review, self.a)
        self.a['review_regions'] = [copy.deepcopy(BOX)]
        server.validate_annotation(self.review, self.a)

    def test_training_needs_explanation(self):
        with self.assertRaises(ValueError):
            server.validate_annotation(self.training, self.a)
        self.a['hint'] = 'Правильная рамка охватывает все видимые части.'
        server.validate_annotation(self.training, self.a)

    def test_export_keeps_all_photos_and_completion_flags(self):
        state = server.fresh_state()
        state['annotations'][self.review] = self.a
        bundle = server.export_bundle(state)
        self.assertEqual((bundle['total'], bundle['completed']), (66, 1))
        entry = next(i for i in bundle['items'] if i['photo_id'] == self.review)
        self.assertEqual(entry['review']['expected_reasons'], {'missing': True})
        self.assertEqual(entry['review']['regions'], [])
        self.assertEqual(entry['gold']['regions'][0]['shape'], 'rectangle')
        self.assertAlmostEqual(entry['gold']['regions'][0]['left'], .1)
        self.assertAlmostEqual(entry['gold']['regions'][0]['height'], .6)
        self.assertEqual(bundle['annotations'][self.review]['gold_regions'], [BOX])

    def test_atomic_save_and_previous_recovery_copy(self):
        previous_path = server.STATE
        with tempfile.TemporaryDirectory() as d:
            try:
                server.STATE = Path(d) / 'saved' / 'annotations.json'
                state = server.fresh_state()
                server.save_state(state)
                state['annotations'][self.review] = self.a
                server.save_state(state)
                self.assertEqual(server.read_state()['annotations'][self.review], self.a)
                self.assertTrue(server.STATE.with_suffix('.previous.json').exists())
            finally:
                server.STATE = previous_path


if __name__ == '__main__':
    unittest.main()
