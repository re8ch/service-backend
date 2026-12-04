"""Bind fresh consumer acceptance to the reviewed closure's schema node."""
import re


def consumer_expectation(config):
    expected = config.get('consumerExpectation')
    if isinstance(expected, dict) and expected.get('kind') == 'release-projection':
        if set(expected) != {'kind', 'schemaHash'} or not isinstance(expected.get('schemaHash'), str) or not re.fullmatch(r'[0-9a-f]{64}', expected['schemaHash']):
            raise ValueError('reviewed release projection schema hash required')
        consumers = [node for node in config.get('nodes', {}).values() if node.get('kind') == 'consumer-schema']
        if len(consumers) != 1 or consumers[0].get('valueDigest') != 'sha256:' + expected['schemaHash']:
            raise ValueError('reviewed consumer expectation differs from closure consumer-schema digest')
        return dict(expected)
    if (not isinstance(expected, dict) or set(expected) != {'descriptorEpoch', 'schemaHash', 'tool'}
            or not isinstance(expected.get('descriptorEpoch'), str)
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', expected['descriptorEpoch'])
            or not isinstance(expected.get('schemaHash'), str)
            or not re.fullmatch(r'[0-9a-f]{64}', expected['schemaHash'])
            or not isinstance(expected.get('tool'), str)
            or not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', expected['tool'])):
        raise ValueError('reviewed consumer epoch, schema hash and tool prerequisite is missing or invalid')
    consumers = [node for node in config.get('nodes', {}).values() if node.get('kind') == 'consumer-schema']
    if len(consumers) != 1 or consumers[0].get('valueDigest') != 'sha256:' + expected['schemaHash']:
        raise ValueError('reviewed consumer expectation differs from closure consumer-schema digest')
    return dict(expected)
