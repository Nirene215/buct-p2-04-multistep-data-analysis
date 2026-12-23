"""Method-specific checks and explicitly requested robustness analyses."""
import itertools
import math
import statistics as st


REASONS = {
    "pearson":"比较成对数值的线性关联。推断依赖独立观测与二元分布假设，边际正态性不能替代联合诊断。",
    "spearman":"按平均秩描述单调关联，保留并列。渐近推断在样本小或并列多时可能不准。",
    "OLS":"含截距的最小二乘拟合用于线性条件均值。系数 t 区间需复核独立、线性、同方差和误差分布。",
    "welch":"比较两个独立组的均值，使用组别方差和近似自由度，无等方差要求。",
    "student":"比较两个独立组均值，合并方差需有方差相近的依据。",
    "mannwhitney":"比较独立样本的秩，处理并列。只有分布形状相近时才解释为位置差异。",
    "anova":"用组间与组内均方的比值比较多个独立组的均值，要求误差近似正态且方差相近。",
    "kruskal":"比较多个独立组的合并秩分布，保留并列校正。总体检验不定位具体组对。",
    "paired_t":"对同一对象后测减前测的差做双侧单样本 t 检验，要求对象间独立且差值近似正态。",
    "wilcoxon":"用非零配对差的带符号秩检验中心位置，要求差值分布近似对称。",
    "chi2":"比较互斥类别的观测频数与独立性下的期望频数，使用未校正 Pearson 卡方近似。",
    "fisher":"在固定边际下比较列联表概率，适用于独立观测的稀疏分类计数。"
}


def caveat(item):
    method = item.get("method","OLS")
    diag = item.get("diagnostics",{})
    alpha = item.get("alpha",.05)
    if method in ("welch","student","anova","kruskal","mannwhitney"):
        if method in ("student","anova") and (diag["levene_median"].get("p") or 0)<alpha:
            return "方差齐性存疑或不可检验，结果需要复核。"
        if any(test.get("p",1)<alpha for test in diag["shapiro"]):
            return "部分组有偏离正态的迹象，须结合样本量与离群点复核。"
        if diag["minimum_group_size"]<5:
            return "至少一组不足 5 个观测，复核小样本近似与区间可靠性。"
    if method in ("chi2","fisher"):
        if diag["zero_cells"]:
            return "存在零格，核实区间及无穷界限，未添加伪计数。"
        if diag["expected_below_5"]:
            return "存在期望频数小于 5 的格，须复核渐近近似。"
    if method in ("paired_t","wilcoxon") and diag.get("difference_shapiro",{}).get("p",1)<alpha:
        return "配对差有偏离正态的迹象，复核差值分布与异常记录。"
    if method=="OLS":
        if diag.get("breusch_pagan",{}).get("p",1)<alpha:
            return "残差有异方差迹象，考虑补做稳健区间。"
        if diag.get("influential_rows"):
            return "有记录超过 Cook 距离筛查线，须回看原始记录，未自动删除。"
    if method=="pearson" and any(diag.get(k,{}).get("p",1)<alpha for k in ("x_shapiro","y_shapiro")):
        return "至少一个边际分布偏离正态，核对散点图、异常点及区间适用性。"
    return ""


def shapiro(values):
    n = len(values)
    if not 3 <= n <= 5000 or min(values)==max(values):
        return dict(n=n,status="not_applicable",reason="需 3 至 5000 个非常量观测")
    try:
        from scipy.stats import shapiro as test
    except ImportError:
        return dict(n=n,status="unavailable",reason="缺少 SciPy")
    w,p = test(values)
    if not all(map(math.isfinite,(w,p))):
        return dict(n=n,status="undefined",reason="数值精度不足")
    return dict(n=n,status="ok",statistic=float(w),p=float(p))


def grouped(samples,levels):
    from scipy import stats as ss
    normal = [dict(level=k,**shapiro(x)) for k,x in zip(levels,samples)]
    groups = [dict(level=k,n=len(x),mean=st.mean(x),sd=st.stdev(x),median=st.median(x),
                   shapiro_p=test.get("p")) for k,x,test in zip(levels,samples,normal)]
    lev = dict(status="undefined",reason="组内绝对偏差无变异")
    if any(len({abs(v-g["median"]) for v in x}) > 1 for x,g in zip(samples,groups)):
        stat,p = ss.levene(*samples,center="median")
        if all(map(math.isfinite,(stat,p))):
            lev = dict(status="ok",statistic=float(stat),p=float(p))
    return dict(groups=groups,levene_median_p=lev.get("p"),
                diagnostics=dict(shapiro=normal,levene_median=lev,
                                 minimum_group_size=min(map(len,samples))))


def regression(x,residual,rows,fit,infer):
    """Use the same complete cases and the original row ordering as the fit."""
    import numpy as np
    n,p = x.shape
    rss = float(residual @ residual)
    out = dict(mean_residual=float(residual.mean()),rss=rss,residual_df=n-p)
    if n<=p or math.sqrt(rss)<=1e-14*float(np.linalg.norm(fit)):
        out.update(status="not_applicable",reason="零残差自由度或近似完全拟合")
        return out
    mse = rss/(n-p)
    q,_ = np.linalg.qr(x,mode="reduced")
    h = (q*q).sum(axis=1)
    values = [float(hj*r*r/(mse*p*(1-hj)**2)) if 1-hj>1e-12 else None
              for hj,r in zip(h,residual)]
    out.update(status="ok",residual_sd=math.sqrt(mse),
               durbin_watson=float(np.diff(residual) @ np.diff(residual)/rss),
               max_leverage=float(h.max()),max_leverage_row=rows[int(h.argmax())]["_row"],
               cook_threshold=4/n,max_cook=max((v for v in values if v is not None),default=None),
               influential_rows=[r["_row"] for r,v in zip(rows,values) if v is not None and v>4/n],
               cook_undefined_rows=[r["_row"] for r,v in zip(rows,values) if v is None])
    if infer:
        out["shapiro"] = shapiro(residual)
        squared = residual**2
        centered = squared-squared.mean()
        total = float(centered @ centered)
        if total>np.finfo(float).eps*float(squared @ squared):
            aux = squared-q @ (q.T @ squared)
            lm = max(0.0,n*(1-float(aux @ aux)/total))
            try:
                from scipy.stats import chi2
                out["breusch_pagan"] = dict(method="Koenker",statistic=lm,df=p-1,
                                             p=float(chi2.sf(lm,p-1)),status="ok")
            except ImportError:
                out["breusch_pagan"] = dict(status="unavailable",reason="缺少 SciPy")
        else:
            out["breusch_pagan"] = dict(status="undefined",reason="残差平方无可分辨变异")
    return out


def signed_rank(d):
    """Two-sided Wilcoxon. The finite distribution conditions on observed absolute ranks."""
    from scipy import stats as ss
    x = [v for v in d if v!=0]
    if not x:
        raise ValueError("配对差全为零，带符号秩无定义")
    doubled = [int(2*r) for r in ss.rankdata([abs(v) for v in x])]
    positive = sum(w for w,v in zip(doubled,x) if v>0)
    total = sum(doubled)
    cutoff = min(positive,total-positive)
    if len(x)<=40:
        counts = [1]+[0]*total
        for w in doubled:
            for i in range(total,w-1,-1):
                counts[i] += counts[i-w]
        p = min(1.0,2*sum(counts[:cutoff+1])/(2**len(x)))
        method = "conditional exact signs"
    else:
        z = abs(2*positive-total)/math.sqrt(sum(w*w for w in doubled))
        p = math.erfc(z/math.sqrt(2))
        method = "normal approximation, ties adjusted"
    return dict(statistic=cutoff/2,p=p,p_method=method,w_plus=positive/2,
                w_minus=(total-positive)/2,nonzero_pairs=len(x),
                effect_name="matched_rank_biserial",effect=(2*positive-total)/total)


def sensitivity(samples,method):
    """Secondary models use the very same rows. No model replaces the primary estimate."""
    from scipy import stats as ss
    if method in ("student","welch","mannwhitney"):
        candidates = {"student":lambda:ss.ttest_ind(*samples,equal_var=True),
                      "welch":lambda:ss.ttest_ind(*samples,equal_var=False),
                      "mannwhitney":lambda:ss.mannwhitneyu(*samples,alternative="two-sided",
                            method="auto" if sum(map(len,samples))<=1000 else "asymptotic")}
    elif method in ("anova","kruskal"):
        candidates = {"anova":lambda:ss.f_oneway(*samples),"kruskal":lambda:ss.kruskal(*samples)}
    elif method in ("pearson","spearman"):
        candidates = {"pearson":lambda:ss.pearsonr(*samples),"spearman":lambda:ss.spearmanr(*samples)}
    else:
        if method=="paired_t":
            return [dict(method="wilcoxon",**signed_rank(samples[0]))]
        candidates = {"paired_t":lambda:ss.ttest_1samp(samples[0],0)}
    result = []
    for label,fn in candidates.items():
        if label==method:
            continue
        try:
            stat,p = fn()[:2]
            if not all(map(math.isfinite,(stat,p))):
                raise ValueError("检验量无定义")
            result.append(dict(method=label,statistic=float(stat),p=float(p),status="ok"))
        except ValueError as exc:
            result.append(dict(method=label,status="undefined",reason=str(exc)))
    return result


def permutation(samples,method):
    """Two-sided absolute statistics or upper-tail between-group sum of squares."""
    import numpy as np
    from scipy.stats import rankdata
    rng = np.random.default_rng(42)
    values = np.concatenate(samples).astype(float)
    if len(values)>50000:
        raise ValueError("超出内置置换规模，请另设预算")
    cases = None
    if method in ("pearson","spearman"):
        a,b = (np.asarray(x,dtype=float) for x in samples)
        if method=="spearman":
            a,b = rankdata(a),rankdata(b)
        n = len(a)
        a,b = a-a.mean(),b-b.mean()
        a,b = a/np.linalg.norm(a),b/np.linalg.norm(b)
        score = lambda idx: abs(float(a @ b[idx]))
        name = "absolute correlation"
        if n<=7:
            cases = (list(idx) for idx in itertools.permutations(range(n)))
    elif method in ("paired_t","wilcoxon"):
        if method=="wilcoxon":
            d = values[values!=0]
            values = np.sign(d)*rankdata(abs(d))
        n = len(values)
        name = "absolute signed rank sum" if method=="wilcoxon" else "absolute paired sum"
        score = lambda signs: abs(float(values @ signs))
        if n<=13:
            cases = itertools.product([-1,1],repeat=n)
    else:
        if method in ("mannwhitney","kruskal"):
            values = rankdata(values)
        n = len(values)
        sizes = list(map(len,samples))
        if len(sizes)==2:
            k = sizes[0]
            total = float(values.sum())
            def score(idx):
                left = float(values[idx[:k]].sum())
                return abs(left/k-(total-left)/(n-k))
            name = "absolute mean difference" if method not in ("mannwhitney","kruskal") else "absolute mean rank difference"
            if n<=1000 and math.comb(n,k)<=10000:
                cases = (list(idx) for idx in itertools.combinations(range(n),k))
        else:
            starts = np.cumsum([0,*sizes[:-1]])
            center = values.mean()
            def score(idx):
                deviations = np.add.reduceat(values[idx],starts)/sizes-center
                return float(np.sum(deviations**2*sizes))
            name = "between-group SS" if method=="anova" else "between-group rank SS"
    signs = method in ("paired_t","wilcoxon")
    observed = score(np.ones(n) if signs else np.arange(n))
    if not math.isfinite(observed):
        raise ValueError("置换统计量非有限，请检查量纲")
    exhaustive = cases is not None
    if not exhaustive:
        repeats = min(4999,max(499,2_000_000//n))
        cases = (rng.choice([-1,1],size=n) if signs else rng.permutation(n) for _ in range(repeats))
    hits = draws = 0
    for idx in cases:
        hits += score(idx) >= observed-1e-12*abs(observed)
        draws += 1
    extra = int(not exhaustive)
    return dict(statistic=observed,statistic_name=name,draws=draws,extreme=hits,
                exact=exhaustive,seed=None if exhaustive else 42,p=(hits+extra)/(draws+extra))
