"""Opt-in inference and uncertainty estimates. No formula strings are evaluated."""
import math
import statistics as st
from collections import Counter


def holm(items, alpha, default="tests"):
    """Retain the Holm interface. Also compute BH within each planned family."""
    families = {}
    for t in items:
        families.setdefault(t.setdefault("family", default), []).append(t)
    for planned in families.values():
        size = len(planned)
        for t in planned:
            t["family_size"] = size
        # Unavailable hypotheses count in m as if p=1 but receive no adjusted p.
        valid = sorted((t for t in planned if t.get("p") is not None), key=lambda t: t["p"])
        adjusted = 0.0
        for i,t in enumerate(valid):
            adjusted = min(1.0, max(adjusted, (size-i)*t["p"]))
            t.update(p_holm=adjusted, reject_holm=adjusted <= alpha)
        adjusted = 1.0
        for i in range(len(valid)-1,-1,-1):
            t = valid[i]
            adjusted = min(adjusted, size*t["p"]/(i+1))
            t.update(p_bh=adjusted, reject_bh=adjusted <= alpha)


def _interval(values, target, alpha, mode):
    import numpy as np
    valid = values[np.isfinite(values)]
    if len(valid) < 0.90 * len(values):
        raise ValueError(f"可估计的自助抽样仅 {len(valid)}/{len(values)}，不报告区间")
    bounds = np.quantile(valid, [alpha/2, 1-alpha/2]).tolist()
    return dict(ci=bounds, ci_for=target, ci_method="bootstrap percentile",
                bootstrap=dict(seed=42, unit=mode, draws=len(values), valid=len(valid)))


def bootstrap(samples, method, target, alpha):
    """Resample independent subjects, within groups except for paired correlations."""
    import numpy as np
    from scipy.stats import rankdata
    rng = np.random.default_rng(42)
    paired = method in ("spearman","wilcoxon")
    n = sum(map(len, samples))
    if n > 50000:
        raise ValueError("自助区间超过内置计算规模，请用专项代码指定抽样预算")
    arrays = [np.asarray(sample, dtype=float) for sample in samples]
    sizes = np.asarray([len(x) for x in arrays])
    vals = []
    draws = min(2000, max(300, 10_000_000 // n))
    batch = max(1, 250000 // n)
    for start in range(0, draws, batch):
        b = min(batch, draws-start)
        if method=="wilcoxon":
            d = rng.choice(arrays[0], (b,sizes[0]))
            ranks = rankdata(abs(d),axis=1) - (d==0).sum(axis=1)[:,None]
            ranks[d==0] = 0
            den = ranks.sum(axis=1)
            num = (ranks*np.sign(d)).sum(axis=1)
            values = np.divide(num,den,out=np.full(b,np.nan),where=den>0)
        elif paired:
            idx = rng.integers(0, sizes[0], (b, sizes[0]))
            x, y = (rankdata(a[idx], axis=1) for a in arrays)
            x, y = x-x.mean(axis=1)[:, None], y-y.mean(axis=1)[:, None]
            num = (x*y).sum(axis=1)
            den = np.sqrt((x*x).sum(axis=1)*(y*y).sum(axis=1))
            values = np.divide(num, den, out=np.full(b, np.nan), where=den>0)
        else:
            blocks = [rng.choice(a, (b, len(a))) for a in arrays]
            x = np.concatenate(blocks, axis=1)
            if method != "anova":
                x = rankdata(x, axis=1)
            sums = np.add.reduceat(x, np.cumsum([0, *sizes[:-1]]), axis=1)
            if method == "mannwhitney":
                u = sums[:, 0] - sizes[0]*(sizes[0]+1)/2
                values = 2*u/(sizes[0]*sizes[1])-1
            else:
                mean = x.mean(axis=1)[:, None]
                between = (((sums/sizes)-mean)**2*sizes).sum(axis=1)
                total = ((x-mean)**2).sum(axis=1)
                values = np.divide(between, total, out=np.full(b, np.nan), where=total>0)
                values = np.clip(values, 0, 1)
        vals.append(values)
    return _interval(np.concatenate(vals), target, alpha, "paired rows" if paired else "within groups")


def _fisher(table, alpha):
    """Conditional exact 2x2 test and equal-tail limits on the odds ratio."""
    (a, b), (c, d) = table
    n = a+b+c+d
    if n > 5000:
        from scipy.stats import fisher_exact
        from scipy.stats.contingency import odds_ratio
        p = float(fisher_exact(table, alternative="two-sided")[1])
        bounds = odds_ratio(table, kind="conditional").confidence_interval(confidence_level=1-alpha)
        ci = [float(bounds.low), float(bounds.high) if math.isfinite(bounds.high) else None]
    else:
        # With fixed margins the top-left cell follows a hypergeometric law.
        lo, hi = max(0, a-d), min(a+b, a+c)
        weights = [math.comb(a+c, lo)*math.comb(b+d, a+b-lo)]
        for x in range(lo, hi):
            weights.append(weights[-1]*(a+c-x)*(a+b-x)//((x+1)*(d-a+x+1)))
        observed = weights[a-lo]
        p = sum(v for v in weights if v <= observed) / sum(weights)
        log_weights = list(map(math.log, weights))

        def limit(lower):
            # Noncentral hypergeometric probabilities are proportional to w[x]*OR**x.
            left, right = -700.0, 700.0
            for _ in range(64):
                mid = (left+right)/2
                logs = [v+i*mid for i, v in enumerate(log_weights)]
                scale = max(logs)
                probs = [math.exp(v-scale) for v in logs]
                tail = probs[a-lo:] if lower else probs[:a-lo+1]
                prob = math.fsum(tail)/math.fsum(probs)
                if (prob < alpha/2) == lower:
                    left = mid
                else:
                    right = mid
            return math.exp((left+right)/2)
        ci = [limit(True) if a > lo else 0.0, limit(False) if a < hi else None]
    ratio = (a*d)/(b*c) if b*c else None
    return dict(statistic=ratio, odds_ratio=ratio, odds_ratio_unbounded=ratio is None,
                effect_name="odds_ratio", effect=ratio, p=p, alternative="two-sided",
                ci=ci, ci_for="odds_ratio", ci_method="conditional exact", ci_upper_unbounded=ci[1] is None)


def _wilson(events,total,alpha):
    z = -st.NormalDist().inv_cdf(alpha/2)
    p = events/total
    center = p+z*z/(2*total)
    span = z*math.sqrt(p*(1-p)/total+(z/(2*total))**2)
    denom = 1+z*z/total
    return (0.0 if not events else (center-span)/denom,
            1.0 if events==total else (center+span)/denom)


def risk_estimates(table,alpha,exact):
    """First column is the event. Compare row 1 with row 2, without adding pseudo-counts."""
    (a,b),(c,d) = table
    n,m = a+b,c+d
    p,q = a/n,c/m
    diff = p-q
    lo,hi = _wilson(a,n,alpha)
    low,high = _wilson(c,m,alpha)
    rd_ci = [diff-math.hypot(p-lo,high-q),diff+math.hypot(hi-p,q-low)]
    rr = p/q if q else None
    if a and c:
        z = -st.NormalDist().inv_cdf(alpha/2)
        delta = z*math.sqrt((1/a-1/n)+(1/c-1/m))
        rr_ci = [rr*math.exp(-delta),rr*math.exp(delta)]
        rr_method = "Katz log"
    else:
        # Simultaneous Wilson intervals with Bonferroni alpha/2 per risk.
        lo,hi = _wilson(a,n,alpha/2)
        low,high = _wilson(c,m,alpha/2)
        rr_ci = [lo/high,hi/low if low>0 else None]
        rr_method = "Bonferroni Wilson"
    return dict(risks=[p,q],zero_cell=0 in (a,b,c,d),risk_difference=diff,
                risk_difference_ci=rd_ci,risk_difference_ci_method="Newcombe Wilson",
                risk_ratio=rr,risk_ratio_ci=rr_ci,risk_ratio_ci_method=rr_method,
                risk_ratio_unbounded=rr is None,risk_ratio_ci_upper_unbounded=rr_ci[1] is None,
                odds_ratio=exact["odds_ratio"],odds_ratio_unbounded=exact["odds_ratio_unbounded"],
                odds_ratio_ci=exact["ci"],odds_ratio_ci_method="conditional exact",
                odds_ratio_ci_upper_unbounded=exact["ci_upper_unbounded"])


def fixed_margins(table,pearson=False):
    """Sample conditional tables. For Fisher–Freeman–Halton compare table probabilities."""
    import numpy as np
    from scipy.special import gammaln
    from scipy.stats import random_table
    obs = np.asarray(table,dtype=int)
    row,col = obs.sum(axis=1),obs.sum(axis=0)
    expected = np.outer(row.astype(float),col)/obs.sum()
    def statistic(t):
        if pearson:
            return (((t-expected)**2)/expected).sum(axis=(-2,-1))
        return gammaln(t+1.).sum(axis=(-2,-1))
    observed = statistic(obs)
    rng = np.random.default_rng(42)
    extreme = 0
    draws = 9999
    batch = max(1,100000//obs.size)
    for start in range(0,draws,batch):
        sample = random_table.rvs(row,col,size=min(draws-start,batch),random_state=rng)
        extreme += int(np.count_nonzero(statistic(sample) >= observed-1e-12*max(1,abs(observed))))
    p = (extreme+1)/(draws+1)
    return dict(method="Pearson fixed margins" if pearson else "Fisher-Freeman-Halton",
                draws=draws,seed=42,extreme=extreme,p=p,mc_se=math.sqrt(p*(1-p)/draws))


def contingency(rows, spec):
    group, field = spec["group"], spec["field"]
    levels = spec["levels"]
    cats = spec.get("categories", list(dict.fromkeys(r[field] for r in rows)))
    if len(cats) < 2 or len(levels) < 2:
        raise ValueError("列联表至少需要两个行类别和两个列类别")
    if len(levels)*len(cats) > 10000:
        raise ValueError("列联表维度过大，请核对是否误把编号当作分类变量")
    counts = Counter((r[group],r[field]) for r in rows)
    table = [[counts[g, k] for k in cats] for g in levels]
    row_sums = list(map(sum, table))
    col_sums = list(map(sum, zip(*table)))
    if not all(row_sums+col_sums):
        raise ValueError("列联表含边际总数为零的行或列，请核实筛选条件")
    n = len(rows)
    expected = [[a*b/n for b in col_sums] for a in row_sums]
    base = dict(categories=cats, observed=table, expected=expected,
                groups=[dict(level=k,n=s) for k,s in zip(levels,row_sums)],
                expected_below_5=sum(v<5 for row in expected for v in row))
    base["diagnostics"] = dict(min_expected=min(map(min,expected)),expected_below_5=base["expected_below_5"],
                               zero_cells=sum(v==0 for row in table for v in row),
                               row_totals=row_sums,column_totals=col_sums)
    chi2 = math.fsum((x-e)**2/e for row, exp in zip(table,expected) for x,e in zip(row,exp))
    df = (len(levels)-1)*(len(cats)-1)
    coeff = min(len(levels)-1,len(cats)-1)
    v = math.sqrt(chi2/(n*coeff))
    base["cramers_v"] = v
    exact = None
    if df==1:
        try:
            exact = _fisher(table,spec["alpha"])
            base.update(risk_estimates(table,spec["alpha"],exact),event=cats[0],reference_group=levels[1])
        except ImportError as exc:
            if spec["method"]=="fisher":
                raise
            base["inference_error"] = f"精确 OR 区间不可用，{exc}"
    result = dict(base, statistic=chi2, df=df, effect_name="cramers_v", effect=v, correction=False)
    if df == 1:
        result["p"] = math.erfc(math.sqrt(chi2/2))
    elif df == 2:
        result["p"] = math.exp(-chi2/2)
    else:
        from scipy.stats import chi2 as dist
        result["p"] = float(dist.sf(chi2, df))
    try:
        if spec.get("sensitivity"):
            if spec["method"]=="fisher":
                result["sensitivity"] = [dict(method="chi2",p=result["p"],statistic=chi2,correction=False)]
            else:
                alt = dict(method="fisher",p=exact["p"]) if exact else fixed_margins(table)
                result["sensitivity"] = [alt]
        if spec.get("permutation"):
            result["permutation"] = fixed_margins(table,pearson=True)
    except (ImportError,ArithmeticError,ValueError) as exc:
        result["inference_error"] = (result.get("inference_error","")+f" 列联表补充计算未完成，{exc}").strip()
    if spec["method"]=="fisher":
        if exact:
            result.pop("df")
            result.pop("correction")
            return dict(result,**exact)
        simulation = fixed_margins(table)
        result.pop("df")
        result.pop("correction")
        # Probability ordering uses the sum of log-factorials, constant margins suppressed.
        result.update(statistic=math.fsum(math.lgamma(v+1) for row in table for v in row),
                      statistic_name="sum_log_cell_factorials",p=simulation["p"],
                      p_method="conditional Monte Carlo",simulation=simulation)
    try:
        import numpy as np
        rng = np.random.default_rng(42)
        b = min(2000, 2_000_000//(len(cats)*len(levels)))
        sampled = np.stack([rng.multinomial(m, np.asarray(line)/m, size=b)
                            for m,line in zip(row_sums,table)],axis=1)
        means = np.asarray(row_sums)[None,:,None]*sampled.sum(axis=1)[:,None,:]/n
        with np.errstate(invalid="ignore"):
            vs = np.sqrt((((sampled-means)**2/means).sum(axis=(1,2)))/(n*coeff))
        result.update(_interval(vs,"cramers_v",spec["alpha"],"within groups"))
    except (ImportError, ValueError) as exc:
        result["inference_error"] = (result.get("inference_error","")+f" 未计算 Cramér V 区间，{exc}").strip()
    return result


def correlation(x, y, r, spec):
    from scipy import stats as ss
    if len(x)<3:
        raise ValueError("不足 3 对，不能可靠检验相关性")
    alpha = spec["alpha"]
    if spec["method"] == "spearman":
        p = float(ss.spearmanr(x,y)[1])
        result = dict(p=p, alternative="two-sided", p_method="asymptotic t")
        try:
            result.update(bootstrap([x,y],"spearman","r",alpha))
        except ValueError as exc:
            result["inference_error"] = f"未计算秩相关区间，{exc}"
        return result
    p = float(ss.pearsonr(x,y)[1])
    result = dict(p=p, alternative="two-sided", p_method="Pearson")
    if len(x)<4:
        result["inference_error"] = "Pearson Fisher z 区间要求至少 4 对"
        return result
    z = st.NormalDist().inv_cdf(1-alpha/2)/math.sqrt(len(x)-3)
    ci = [r,r] if abs(r)==1 else [math.tanh(math.atanh(r)+k*z) for k in (-1,1)]
    return dict(**result, ci=ci, ci_for="r", ci_method="Fisher z")


def coefficients(x, beta, residual, spec):
    import numpy as np
    from scipy import stats as ss
    df = len(x)-len(beta)
    if df <= 0 or np.linalg.norm(residual) <= 1e-14*np.linalg.norm(x @ beta):
        raise ValueError("零残差自由度或近似完全拟合，无法估计可信的系数标准误")
    _, sv, vt = np.linalg.svd(x,full_matrices=False)
    scale = np.sqrt((residual @ residual)/df)
    errors = np.sqrt(np.sum((vt.T/sv)**2,axis=1))*scale
    critical = float(ss.t.isf(spec["alpha"]/2,df))
    table = []
    for name, value, se in zip([None,*spec["x"]],beta.tolist(),errors.tolist()):
        t = value/se
        table.append(dict(term=name,estimate=value,se=se,t=t,p=float(2*ss.t.sf(abs(t),df)),
                          ci=[value-critical*se,value+critical*se]))
    holm(table,spec["alpha"],spec.get("coefficient_family","OLS.coefficients"))
    return dict(coefficient_table=table, ci_method="OLS t", residual_sd=float(scale))
