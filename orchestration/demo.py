"""Create only new Stage 9 synthetic inputs. Never overwrite evidence."""
from pathlib import Path
from orchestration.registry import resolve_report, require

FILES = {
    "data/synthetic/stage9/SSP_portfolio_2026-11.csv": (
        "Day,Demand Source,Inventory,Served Impressions,Revenue USD\n"
        "2026-11-01,Beta Demand,Display,4000000,40000.00\n"
        "2026-11-02,Beta Demand,Video,3000000,30000.00\n"
        "2026-11-01,Gamma Demand,Display,2000000,20000.00\n"
        "2026-11-02,Gamma Demand,Video,2000000,20000.00\n"
    ),
    "data/synthetic/stage9/DSP_beta_2026-11.csv": (
        "Date (US),Buyer,Media,Billable,Spend USD\n"
        "11/01/2026,Beta Exchange,banner,3800000,38000.00\n"
        "11/02/2026,Beta Exchange,instream,2850000,28500.00\n"
    ),
    "data/synthetic/stage9/DSP_gamma_2026-11.csv": (
        "Day,DSP,Type,Imps,Revenue\n"
        "2026-11-01,Gamma DSP,display,1800000,18000.00\n"
        "2026-11-02,Gamma DSP,video,1800000,18000.00\n"
    ),
}


def create_demo_reports(root, include_gamma=False):
    created = []
    for relative, content in FILES.items():
        if not include_gamma and "DSP_gamma" in relative:
            continue
        target = resolve_report(root, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8")
        try:
            with target.open("xb") as file:
                file.write(data)
        except FileExistsError:
            require(target.read_bytes() == data,
                    f"Existing synthetic report differs; not overwritten: {relative}")
        created.append(target)
    return created
