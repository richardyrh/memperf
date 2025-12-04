#!/usr/bin/env bash
set -euo pipefail

# Regenerate traffic summary and models
python3 ./traffic_parser.py --dir reports --csv reports/traffic_summary.csv --json reports/traffic_summary.json
python3 ./throughput_model.py > reports/optimal_throughput.csv
python3 ./latency_analysis.py
python3 ./analysis_plots.py

# To dump fsdb (commented out because it is slow; uncomment as needed):
# for f in none.{random,strided,tiled,swizzled}{,.coal,.filter,.noser,.nobuf,.4c}.fsdb; do
#   [ -f "$f" ] || continue
#   echo "fsdbreport $f"
#   fsdbreport "$f" -csv \
#     -s /TestDriver/testHarness/chiptop0/system/cluster_prci_domain/element_reset_domain_element/tile_prci_domain/element_reset_domain_muon_tile_mem/traffic_smem_0/auto_out_a_ready -a req_ready \
#     /TestDriver/testHarness/chiptop0/system/cluster_prci_domain/element_reset_domain_element/tile_prci_domain/element_reset_domain_muon_tile_mem/traffic_smem_0/auto_out_a_valid -a req_valid \
#     /TestDriver/testHarness/chiptop0/system/cluster_prci_domain/element_reset_domain_element/tile_prci_domain/element_reset_domain_muon_tile_mem/traffic_smem_0/auto_out_d_valid -a resp_fire \
#     /TestDriver/testHarness/chiptop0/system/cluster_prci_domain/element_reset_domain_element/tile_prci_domain/element_reset_domain_muon_tile_mem/time_0 -a time \
#     -of d -o "$f.csv"
# done
