from orchestra.pi_read_metrics import Activity


def test_missing_detail_is_unknown_and_never_echoes_arguments():
    activity = Activity()
    for details in [None, 1, {}, {'leafRead': {'lines': True, 'repeated': 1}},
                    {'leafRead': {'lines': 1, 'repeated': 2}},
                    {'leafRead': {'lines': 2, 'repeated': 1}}, {'leafRead': {'lines': 5, 'repeated': 5}}]:
        activity.observe(dict(type='tool_execution_start', toolName='read', args={'path': 'private'}))
        activity.observe(dict(type='tool_execution_end', toolName='read', isError=False,
                              result={'details': details, 'content': 'private'}))
    assert activity.summary()['before_first_write'] is None
    for name in ('edit', 'bash', 'write'):
        activity.observe(dict(type='tool_execution_start', toolName=name))
    assert activity.summary() == dict(calls=10, before_first_write=7, reads=7, measured=2,
                                      lines=7, repeated_lines=6, duplicate_reads=1)
