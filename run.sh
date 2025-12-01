python3 ../traffic_parser.py --dir . --csv traffic_summary.csv --json traffic_summary.json
python3 ../throughput_model.py > optimal_throughput.csv

# to dump fsdb:
# fsdbreport <path_to_fsdb> -csv -s /TestDriver/testHarness/chiptop0/system/cluster_prci_domain/element_reset_domain_element/tile_prci_domain/element_reset_domain_muon_tile_mem/traffic_smem_0/auto_out_a_ready -a req_ready /TestDriver/testHarness/chiptop0/system/cluster_prci_domain/element_reset_domain_element/tile_prci_domain/element_reset_domain_muon_tile_mem/traffic_smem_0/auto_out_a_valid -a req_valid /TestDriver/testHarness/chiptop0/system/cluster_prci_domain/element_reset_domain_element/tile_prci_domain/element_reset_domain_muon_tile_mem/traffic_smem_0/auto_out_d_valid -a resp_fire /TestDriver/testHarness/chiptop0/system/cluster_prci_domain/element_reset_domain_element/tile_prci_domain/element_reset_domain_muon_tile_mem/time_0 -a time -of d -o <path_to_csv>
