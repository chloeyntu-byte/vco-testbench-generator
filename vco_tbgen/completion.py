"""Route a validated, frozen TB plan to the requested materializer."""
from .spec import plan
from .transaction import _locked, _target


def materialize(spec,completion_plan=None,*, replace_revision=None):
    frozen=plan(spec)
    if completion_plan is not None and completion_plan!=frozen:raise ValueError('stale or modified completion plan')
    if frozen['status']!='ready':return {'schema':'vco-tbgen.materialized.v1','status':'needs_input','plan':frozen}
    _target(spec)
    action = 'fixture' if spec.get('completeness') == 'L-b' else 'materialize'
    extra = {'plan': frozen}
    if replace_revision is not None:
        if action != 'materialize' or spec.get('source', {}).get('kind') != 'vco.tb-request.v1':
            raise ValueError('Confirmed cell replacement requires a work-library TB request')
        extra['replace_revision'] = replace_revision
    return _locked(action, spec, extra)
