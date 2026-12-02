#!/usr/bin/env python3
"""Read the complete authenticated Release connection for retention."""
import json
import os
import subprocess
import sys


QUERY = """query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    releases(first: 100, after: $endCursor, orderBy: {field: CREATED_AT, direction: DESC}) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes { databaseId tagName isDraft isPrerelease publishedAt }
    }
  }
}"""
FIELDS = {'id': 'databaseId', 'tag_name': 'tagName', 'draft': 'isDraft',
          'prerelease': 'isPrerelease', 'published_at': 'publishedAt'}


def inventory(responses):
    if not isinstance(responses, list) or not responses:
        raise ValueError('Missing GraphQL Release inventory pages')
    pages, cursors = [], set()
    total = None
    for index, response in enumerate(responses):
        if response.get('errors'):
            raise ValueError('GraphQL returned Release inventory errors')
        releases = response['data']['repository']['releases']
        count = releases['totalCount']
        if type(count) is not int or count < 0 or (total is not None and count != total):
            raise ValueError('Inconsistent GraphQL Release inventory total')
        total = count
        nodes = releases['nodes']
        page_info = releases['pageInfo']
        more = index < len(responses) - 1
        cursor = page_info['endCursor']
        if (page_info['hasNextPage'] is not more or not isinstance(nodes, list)
                or (len(nodes) != 100 if more else not 1 <= len(nodes) <= 100)
                or (more and (not isinstance(cursor, str) or not cursor or cursor in cursors))):
            raise ValueError('Invalid or incomplete GraphQL Release inventory pagination')
        if more:
            cursors.add(cursor)
        if any(not isinstance(node, dict) or any(field not in node for field in FIELDS.values())
               for node in nodes):
            raise ValueError('Invalid Release inventory entry in GraphQL response')
        pages.append([{key: node[field] for key, field in FIELDS.items()} for node in nodes])
    if sum(map(len, pages)) != total:
        raise ValueError('GraphQL Release inventory count does not match its total')
    return pages


def main():
    try:
        owner, name = os.environ['GITHUB_REPOSITORY'].split('/')
        response = subprocess.check_output([
            'gh', 'api', 'graphql', '--paginate', '--slurp', '-f', 'owner=' + owner,
            '-f', 'name=' + name, '-f', 'query=' + QUERY], timeout=30)
        print(json.dumps(inventory(json.loads(response))))
    except subprocess.SubprocessError:
        sys.exit('GitHub CLI could not complete GraphQL Release inventory read')
    except (AttributeError, KeyError, TypeError, ValueError, OSError) as error:
        sys.exit(f'Could not read GraphQL Release inventory: {error}')


if __name__ == '__main__':
    main()
