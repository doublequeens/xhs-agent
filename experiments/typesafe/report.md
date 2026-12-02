# TypeSafe experiments — 2026-09-20 13:36:59

## exp1_domain_routing
exp1_domain_routing: current 6/12 correct, jev 12/12 correct
  [秋冬身体乳怎么选不假白] expected=beauty/bodycare current=beauty/bodycare(conf 0.8) jev=beauty/bodycare(p=1.0, conf=1.0) in_scope=0.96
  [新手化妆底妆避坑指南] expected=beauty/makeup_basics current=beauty/makeup_basics(conf 0.8500000000000001) jev=beauty/makeup_basics(p=1.0, conf=1.0) in_scope=0.97
  [黑眼圈和眼周细纹怎么淡化] expected=beauty/skincare current=healthy_lifestyle/daily_habits(conf 0.5) jev=beauty/skincare(p=1.0, conf=1.0) in_scope=0.95
  [毛孔粗大出油怎么办] expected=beauty/skincare current=healthy_lifestyle/daily_habits(conf 0.5) jev=beauty/skincare(p=1.0, conf=1.0) in_scope=0.94
  [刷酸后爆皮泛红修复] expected=beauty/skincare current=healthy_lifestyle/daily_habits(conf 0.5) jev=beauty/skincare(p=1.0, conf=1.0) in_scope=0.9
  [熬夜后护肤急救步骤] expected=beauty/skincare current=beauty/skincare(conf 0.6) jev=beauty/skincare(p=1.0, conf=1.0) in_scope=0.96
  [练完腿第二天酸痛还能练吗] expected=healthy_lifestyle/exercise current=healthy_lifestyle/daily_habits(conf 0.5) jev=healthy_lifestyle/exercise(p=0.91, conf=0.9) in_scope=0.51
  [每天三升水喝出好皮肤] expected=healthy_lifestyle/hydration current=healthy_lifestyle/daily_habits(conf 0.5) jev=healthy_lifestyle/hydration(p=0.79, conf=0.76) in_scope=0.91
  [办公室久坐腰疼怎么缓解] expected=healthy_lifestyle/sedentary_habits current=healthy_lifestyle/sedentary_habits(conf 0.8500000000000001) jev=healthy_lifestyle/sedentary_habits(p=1.0, conf=1.0) in_scope=0.61
  [睡前总是胡思乱想睡不着] expected=wellness/sleep current=healthy_lifestyle/daily_habits(conf 0.5) jev=wellness/sleep(p=1.0, conf=1.0) in_scope=0.77
  [压力大想吃甜食怎么办] expected=wellness/stress_management current=wellness/stress_management(conf 0.8) jev=wellness/stress_management(p=0.96, conf=0.95) in_scope=0.85
  [体检前需要注意什么饮食] expected=healthy_lifestyle/nutrition_basics current=healthy_lifestyle/nutrition_basics(conf 0.8) jev=healthy_lifestyle/nutrition_basics(p=0.98, conf=0.97) in_scope=0.6

## exp4b_rerank_pairwise
exp4b_rerank_pairwise: rank of best result (0 = first), provider vs jev:
  [防晒霜补涂频率] best=r1 provider_rank=1 jev_rank=0 top1=True probs={'r0': 0.07, 'r1': 0.98, 'r2': 0.02, 'r3': 0.02, 'r4': 0.02, 'r5': 0.02}
  [熬夜对皮肤的影响] best=r2 provider_rank=2 jev_rank=0 top1=True probs={'r0': 0.03, 'r1': 0.03, 'r2': 0.92, 'r3': 0.06, 'r4': 0.04, 'r5': 0.03}
  [走路锻炼是否足够] best=r2 provider_rank=2 jev_rank=0 top1=True probs={'r0': 0.04, 'r1': 0.03, 'r2': 0.83, 'r3': 0.06, 'r4': 0.03, 'r5': 0.21}
  avg rank: provider 1.67 -> jev 0.00; jev top-1 3/3

# totals: 15 requests, 18424 in / 2988 out tokens
