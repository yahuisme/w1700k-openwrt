"""Validate pagination metadata before any Release retention selection."""
import copy
import unittest

from scripts.release_inventory import inventory
from release_inventory_fixture import graphql_response


class GraphQLInventoryTests(unittest.TestCase):
    def setUp(self):
        rows = [dict(id=i, tag_name=f'tag-{i}', draft=i == 201, prerelease=False,
                     published_at=None if i == 201 else '2026-01-01T00:00:00Z') for i in range(1, 202)]
        self.pages = [rows[:100], rows[100:200], rows[200:]]
        self.responses = graphql_response(self.pages)

    def test_full_inventory_preserves_drafts_and_numeric_ids(self):
        self.assertEqual(inventory(self.responses), self.pages)

    def test_incomplete_or_inconsistent_inventory_is_rejected(self):
        for fault, diagnostic in (
            ('partial-errors', 'inventory errors'), ('lost-page', 'pagination'),
            ('total-changed', 'inventory total'), ('short-total', 'does not match'),
            ('repeated-cursor', 'pagination'), ('missing-cursor', 'pagination'),
        ):
            with self.subTest(fault=fault):
                responses = copy.deepcopy(self.responses)
                connections = [r['data']['repository']['releases'] for r in responses]
                if fault == 'partial-errors':
                    responses[-1]['errors'] = [{'message': 'fixture partial data'}]
                elif fault == 'lost-page':
                    responses.pop()
                elif fault == 'total-changed':
                    connections[-1]['totalCount'] += 1
                elif fault == 'short-total':
                    for c in connections:
                        c['totalCount'] += 1
                elif fault == 'repeated-cursor':
                    connections[1]['pageInfo']['endCursor'] = connections[0]['pageInfo']['endCursor']
                elif fault == 'missing-cursor':
                    connections[1]['pageInfo']['endCursor'] = None
                with self.assertRaisesRegex(ValueError, diagnostic):
                    inventory(responses)
