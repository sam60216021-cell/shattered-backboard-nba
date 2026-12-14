"""Verify the repository's scheduled GitHub job without sharing a permanent key."""
import jwt
from jwt import PyJWKClient


class SchedulerIdentityError(ValueError):
    pass

ISSUER = 'https://token.actions.githubusercontent.com'
AUDIENCE = 'https://shattered-backboard-nba.onrender.com/nba/reports/jobs'
REPOSITORY = 'sam60216021-cell/shattered-backboard-nba'
REPOSITORY_ID = '1411437832'
OWNER_ID = '228027223'
WORKFLOW = REPOSITORY + '/.github/workflows/automatic-reports.yml@refs/heads/main'
_KEYS = PyJWKClient(ISSUER + '/.well-known/jwks', timeout=10)


def verify_scheduler(authorization):
    if not authorization.startswith('Bearer '):
        raise ValueError('Scheduler authentication required')
    token = authorization[7:]
    if not token or len(token) > 20000:
        raise ValueError('Invalid scheduler token')
    key = _KEYS.get_signing_key_from_jwt(token).key
    claims = jwt.decode(token, key, algorithms=['RS256'], issuer=ISSUER, audience=AUDIENCE,
        options={'require': ['exp','iat','nbf','iss','aud','sub','repository','repository_id','repository_owner_id','ref','workflow_ref','event_name']})
    expected = {'repository': REPOSITORY, 'ref': 'refs/heads/main', 'workflow_ref': WORKFLOW,
                'repository_id': REPOSITORY_ID, 'repository_owner_id': OWNER_ID}
    for name, value in expected.items():
        if claims[name] != value:
            raise SchedulerIdentityError('Unexpected ' + name)
    # GitHub can issue either legacy subjects or subjects with immutable owner/repo IDs.
    # Both still require the signed IDs, exact main-branch workflow and audience above.
    owner, repo = REPOSITORY.split('/')
    subjects = {'repo:' + REPOSITORY + ':ref:refs/heads/main',
                f'repo:{owner}@{OWNER_ID}/{repo}@{REPOSITORY_ID}:ref:refs/heads/main'}
    if claims['sub'] not in subjects:
        raise SchedulerIdentityError('Unexpected sub')
    if claims['event_name'] not in ('schedule','workflow_dispatch','push'):
        raise SchedulerIdentityError('Unexpected event_name')
    return claims
