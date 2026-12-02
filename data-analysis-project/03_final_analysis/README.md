# 서울 지하철과 시간별 강수: 3차 분석

2023~2025년 서울교통공사와 기상청 서울 ASOS 자료로 강수 수준과 시간대별 승차 건수의 관찰된 관계를 분석합니다. 3차 시간 비교는 4~10월의 공휴일을 제외한 평일이며, 2차는 공휴일을 포함한 일강수 기준 기초 탐색이므로 표본과 강수 단위가 다릅니다.

강수량 빈칸을 0으로 채우지 않습니다. 기준으로 사용하는 미확인 무강수 후보는 확정 무강수일이 아닙니다. 지하철 승차 건수만으로 인과 효과나 다른 교통수단 이용을 확인할 수 없습니다.

## 실행에 필요한 자료

2차 분석에서 생성된 세 자료를 동일한 상대 경로에 준비합니다.

```text
results/tables/hourly_subway.csv
results/interim/tables/daily_joined.csv
results/interim/enriched_eda/daily_period_observations.csv
results/interim/enriched_eda/seasonal_daily_comparison.csv
```

이 파일들은 인접한 `02_interim_report/results/`의 같은 상대 경로에서 얻거나 2차 파이프라인을 실행해 만들 수 있습니다. 다음 기상청 원본 자료도 준비해야 합니다.

```text
data/raw/weather/asos_seoul_2023_2025.csv
data/raw/weather/asos_seoul_hourly_2023_2025.zip
```

시간자료 ZIP은 2023·2024·2025년 서울(108) 파일셋 3개 ZIP을 포함하는 원본 묶음입니다. 기상자료는 기상자료개방포털에서 내려받습니다. 원자료와 중간 결합 데이터는 현재 저장소에 포함하지 않습니다.

## 실행

Python 환경에 `requirements.txt`를 설치하고, 이 폴더를 작업 위치로 하여 실행합니다.

```bash
python -m pip install -r requirements.txt
python scripts/execute_final_notebook.py
```

노트북은 2차 일치 점검, 시간별 분석, 시간대 직접 대비, 기준·군집 민감도와 독립 검증을 각각 수행합니다. 작은 결과표와 그래프는 `results/hourly_extension/tables/` 및 `figures/`에 생성됩니다. 시간별 결합자료는 재실행 과정에서 생성되며 Git에는 포함하지 않습니다.

`period_contrasts.csv`의 구간은 개별 95% 구간입니다. `p_holm_within_model`은 각 모형의 여섯 시간대 대비를 한 묶음으로 조정한 p값입니다. 날짜·주 단위 군집 검사는 모든 날짜 간 자기상관을 해결하지 않습니다.
