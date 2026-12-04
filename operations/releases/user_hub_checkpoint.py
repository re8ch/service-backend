"""One User Hub state-CM CAS checkpoint around the existing SSA executor."""
import argparse
import json
from pathlib import Path
from operation_materialize import state_patch
from unified_bundle import canonical,digest,validate_schema

NAME='ssa-state-user-hub-runtime'
KEY='user-hub-inflight.json'
RELEASE='user-hub-runtime'


def checked_cm(path):
    value=json.loads(Path(path).read_text());meta=value.get('metadata',{})
    if (value.get('kind')!='ConfigMap' or meta.get('name')!=NAME or meta.get('namespace')!='auth'
            or any(not isinstance(meta.get(k),str) or not meta[k] for k in ['uid','resourceVersion'])):
        raise ValueError('exact existing User Hub state UID/resourceVersion required')
    return value


def checked_operation(path):
    value=json.loads(Path(path).read_text());validate_schema(value,'release-operation.schema.json')
    if value['releaseId']!=RELEASE or value['target']!='re8ch/auth':
        raise ValueError('checkpoint operation belongs to another release')
    return value


def marker(operation,attempt):
    if type(attempt) is not int or attempt<1:raise ValueError('positive workflow attempt required')
    return {'operationId':operation['operationId'],'requestDigest':digest(canonical(operation)),
            'artifactDigest':operation['bundle']['digest'],'sourceRevision':operation['github']['commit'],
            'publisherRun':operation['github']['runId'],'runAttempt':attempt,'status':'executing'}


def begin(configmap,operation,attempt,output):
    cm=checked_cm(configmap);op=checked_operation(operation)
    if KEY in cm.get('data',{}):
        raise ValueError('prior User Hub outcome requires reviewed runtime readback; do not retry')
    value={'metadata':{k:cm['metadata'][k] for k in ['uid','resourceVersion']},
           'data':{KEY:canonical(marker(op,attempt)).decode()}}
    Path(output).write_bytes(canonical(value))


def confirm_started(original,confirmed,operation,attempt):
    before=checked_cm(original);after=checked_cm(confirmed);op=checked_operation(operation)
    if after['metadata']['uid']!=before['metadata']['uid']:
        raise ValueError('User Hub state was replaced during checkpoint')
    expected={**before.get('data',{}),KEY:canonical(marker(op,attempt)).decode()}
    if after.get('data',{})!=expected:
        raise ValueError('User Hub checkpoint or accepted state changed unexpectedly')


def finish(configmap,operation,attempt,state_dir,result_path,output):
    cm=checked_cm(configmap);op=checked_operation(operation)
    expected=marker(op,attempt)
    if json.loads(cm.get('data',{}).get(KEY,'null'))!=expected:
        raise ValueError('User Hub checkpoint does not bind this exact operation/source/attempt')
    result=json.loads(Path(result_path).read_text());validate_schema(result,'release-operation-result.schema.json')
    if result['operationId']!=op['operationId'] or result['requestDigest']!=expected['requestDigest'] or result['approvedDigest']!=op['bundle']['digest']:
        raise ValueError('User Hub executor result differs from checkpoint')
    # Reuse the shared failure-aware state/outbox materializer with OUR checkpoint
    # response as its baseline. Never absorb an execution-time fresh GET.
    state_patch(Path(configmap),Path(state_dir),RELEASE,Path(result_path),Path(output))
    value=json.loads(Path(output).read_text()) if Path(output).exists() else {'metadata':{},'data':{}}
    value['metadata'].update({k:cm['metadata'][k] for k in ['uid','resourceVersion']})
    complete=(result['outcome']=='healthy' and result['health']['status']=='healthy'
              and result['observedDigest']==result['approvedDigest'])
    if complete:
        state_file=Path(state_dir)/'state'/(RELEASE+'.json')
        if not state_file.is_file():raise ValueError('healthy User Hub result lacks durable accepted state')
        state=json.loads(state_file.read_text());validate_schema(state,'release-accepted-state.schema.json')
        if (state['releaseId']!=RELEASE or state['appliedDigest']!=op['bundle']['digest']
                or state.get('healthyDigest')!=op['bundle']['digest'] or state['blocked']
                or state['payloadDigest']!=op['bundle']['payloadDigest']
                or state['inventoryDigest']!=op['inventoryDigest']):
            raise ValueError('healthy User Hub result differs from accepted state')
    value['data'][KEY]=None if complete else canonical({**expected,'status':'blocked','resultDigest':digest(canonical(result))}).decode()
    Path(output).write_bytes(canonical(value))



def confirm_finished(original,patch,confirmed):
    before=checked_cm(original);after=checked_cm(confirmed);changes=json.loads(Path(patch).read_text())
    if after['metadata']['uid']!=before['metadata']['uid']:
        raise ValueError('User Hub state was replaced during persistence')
    expected=dict(before.get('data',{}))
    for key,value in changes.get('data',{}).items():
        if value is None:expected.pop(key,None)
        else:expected[key]=value
    if after.get('data',{})!=expected:
        raise ValueError('User Hub executor state was not durably confirmed')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['begin','confirm','finish','confirm-finished'])
    parser.add_argument('--configmap',type=Path,required=True)
    parser.add_argument('--operation',type=Path,required=True)
    parser.add_argument('--attempt',type=int,required=True)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--confirmed',type=Path)
    parser.add_argument('--state-dir',type=Path)
    parser.add_argument('--result',type=Path)
    parser.add_argument('--patch',type=Path)
    args=parser.parse_args()
    if args.command=='begin':begin(args.configmap,args.operation,args.attempt,args.output)
    elif args.command=='confirm':confirm_started(args.configmap,args.confirmed,args.operation,args.attempt)
    elif args.command=='finish':finish(args.configmap,args.operation,args.attempt,args.state_dir,args.result,args.output)
    else:confirm_finished(args.configmap,args.patch,args.confirmed)


if __name__=='__main__':main()
