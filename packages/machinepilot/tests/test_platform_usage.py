from machinepilot.core.application import Application
from machinepilot.core.state import State
from machinepilot.layout import Layout


def test_usage_counts_real_results_once_not_cache_and_keeps_unknown(tmp_path):
    app=Application(Layout.resolve(tmp_path/'control'))
    agent={'status':'success','cost_usd':0.125,'duration_seconds':1,'usage':{'input_tokens':2}}
    try:
        with State(app.layout.paths.state) as state:
            for value in ({'data':{'agent':agent}}, {'data':{'classification':{'cached':True,'model_called':False,'agent':agent}}}):
                run_id=state.queue('fixture','operate',{})
                state.finish_run(run_id,'success',value)
        assert app.usage()['cost_usd']==0.125
        assert app.usage()['agent_results']==1
        unknown={**agent,'cost_usd':None,'status':'failed'}
        with State(app.layout.paths.state) as state:
            run_id=state.queue('fixture','operate',{})
            state.finish_run(run_id,'failed',{'data':{'agent':unknown}})
        result=app.usage()
        assert result['cost_usd'] is None and result['known_cost_usd']==0.125
        assert result['agent_results']==2 and result['unknown_cost_results']==1
    finally:app.close()
