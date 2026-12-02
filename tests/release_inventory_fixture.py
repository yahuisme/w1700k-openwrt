"""Render Release inventory pages as GitHub GraphQL replies for local gh stubs."""
import inspect
import json

from scripts.release_inventory import QUERY

GRAPHQL_API = ['api', 'graphql', '--paginate', '--slurp', '-f', 'owner=fixture',
               '-f', 'name=repo', '-f', 'query=' + QUERY]
REST_API = ['api', '--paginate', '--slurp', 'repos/fixture/repo/releases?per_page=100']


def graphql_response(pages):
    total = sum(map(len, pages))
    fields = dict(id='databaseId', tag_name='tagName', draft='isDraft',
                  prerelease='isPrerelease', published_at='publishedAt')
    responses = []
    for index, page in enumerate(pages):
        more = index < len(pages) - 1
        releases = dict(totalCount=total,
                        pageInfo=dict(hasNextPage=more, endCursor=f"cursor-{index}" if more else None),
                        nodes=[{fields[key]: value for key, value in row.items() if key in fields}
                               for row in page])
        responses.append(dict(data=dict(repository=dict(releases=releases))))
    return responses


def print_inventory(pages):
    print(json.dumps(graphql_response(pages)))


def print_inventory_file(path):
    text = path.read_text()
    try:
        pages = json.loads(text)
    except ValueError:
        print(text)
    else:
        print_inventory(pages)


# Stubs using this fragment already import json.
GRAPHQL_STUB = (f"GRAPHQL_API = {GRAPHQL_API!r}\nREST_API = {REST_API!r}\n"
                + "\n".join(map(inspect.getsource, (graphql_response, print_inventory, print_inventory_file))))
