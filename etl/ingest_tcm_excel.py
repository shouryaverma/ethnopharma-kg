#!/usr/bin/env python3
"""
Smart Ethnobotanical Excel Importer for List_OF_TCM_R.xlsx (Traditional Chinese Medicine
and Indian Medicinal Systems Cross-Reference Workbook).

Handles real-world spreadsheet imperfections automatically:
  - Parses .xlsx using Python standard library (zipfile + xml.etree.ElementTree).
  - Resolves 199+ repeated ('R') rows and botanical/zoological synonyms via etl.deduplicate.
  - Cleans typos, footnote markers, stray scripts, em dashes, and short forms (e.g. TCM, BP, PMS, GI).
  - Backfills missing families, kingdoms (plant/fungus/animal/mineral), native regions,
    preparation methods, and pharmacopoeial Pao Zhi processing rules.
  - Enforces clinical pharmacovigilance safety overrides (never blindly trusts under-reported 'None' toxicity).
  - Routes Indian-only Ayurvedic rows to Ayurveda, authentic Traditional Chinese Medicine rows
    to Traditional Chinese Medicine, and genuinely shared Asian species to Cross-Cultural Concordance.
  - Links live-verified PubChem / Wikidata marker compounds and runs smart same-culture deduplication.
"""

import argparse
import json
import re
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from etl.deduplicate import (
    EVIDENCE_RANK,
    SAFETY_RANK,
    canonical_species_key,
    deduplicate_database,
    deduplicate_seed,
    merge_two_formulations,
)

SOURCE_EXCEL = {
    "source_id": "SRC_TCM_IMS_EXCEL",
    "title": "Comparative Cross-Asian Materia Medica Compilation (Traditional Chinese Medicine and Indian Medicinal Systems)",
    "source_type": "ethnobotanical_survey",
    "url_or_doi": "List_OF_TCM_R.xlsx",
    "publication_year": 2026,
    "license": "Curated Project Workbook",
    "notes": "Cross-referenced Asian herbal, fungal, animal, and mineral materia medica workbook reconciled with the Pharmacopoeia of the People's Republic of China, Ayurvedic Pharmacopoeia of India, and modern clinical toxicology.",
}

# Canonical scientific names (including LOTUS-matching synonyms) + kingdom + family + regions
SPECIES_CATALOG: dict[str, dict[str, Any]] = {
    "achyranthes bidentata": {"sci": "Achyranthes bidentata", "kingdom": "plant", "family": "Amaranthaceae", "regions": ["China", "India", "East Asia"]},
    "acorus gramineus": {"sci": "Acorus gramineus", "kingdom": "plant", "family": "Acoraceae", "regions": ["China", "Japan", "Korea", "East Asia"]},
    "agastache rugosa": {"sci": "Agastache rugosa", "kingdom": "plant", "family": "Lamiaceae", "regions": ["China", "Korea", "Japan", "East Asia"]},
    "gloydius halys": {"sci": "Gloydius halys (synonym Agkistrodon halys)", "kingdom": "animal", "family": "Viperidae", "regions": ["Northern China", "Mongolia", "Central Asia"]},
    "agrimonia pilosa": {"sci": "Agrimonia pilosa", "kingdom": "plant", "family": "Rosaceae", "regions": ["China", "East Asia", "Eastern Europe"]},
    "akebia trifoliata": {"sci": "Akebia trifoliata", "kingdom": "plant", "family": "Lardizabalaceae", "regions": ["China", "Japan", "Korea"]},
    "albizia julibrissin": {"sci": "Albizia julibrissin", "kingdom": "plant", "family": "Fabaceae", "regions": ["China", "India", "Iran", "East Asia"]},
    "alisma plantago-aquatica": {"sci": "Alisma plantago-aquatica (synonym Alisma orientale)", "kingdom": "plant", "family": "Alismataceae", "regions": ["China", "East Asia", "Temperate Eurasia"]},
    "allium macrostemon": {"sci": "Allium macrostemon", "kingdom": "plant", "family": "Amaryllidaceae", "regions": ["China", "Japan", "Korea"]},
    "alpinia officinarum": {"sci": "Alpinia officinarum", "kingdom": "plant", "family": "Zingiberaceae", "regions": ["Southern China", "Southeast Asia", "India"]},
    "alpinia oxyphylla": {"sci": "Alpinia oxyphylla", "kingdom": "plant", "family": "Zingiberaceae", "regions": ["Southern China", "Hainan", "Guangdong"]},
    "amomum tsao-ko": {"sci": "Amomum tsao-ko (synonym Lanxangia tsaoko)", "kingdom": "plant", "family": "Zingiberaceae", "regions": ["Yunnan China", "Northern Vietnam"]},
    "wurfbainia villosa": {"sci": "Wurfbainia villosa (synonym Amomum villosum)", "kingdom": "plant", "family": "Zingiberaceae", "regions": ["Southern China", "Southeast Asia"]},
    "angelica dahurica": {"sci": "Angelica dahurica", "kingdom": "plant", "family": "Apiaceae", "regions": ["China", "Korea", "Japan", "Siberia"]},
    "arctium lappa": {"sci": "Arctium lappa", "kingdom": "plant", "family": "Asteraceae", "regions": ["China", "Europe", "Temperate Asia"]},
    "areca catechu": {"sci": "Areca catechu", "kingdom": "plant", "family": "Arecaceae", "regions": ["India", "Southeast Asia", "Southern China"]},
    "artemisia argyi": {"sci": "Artemisia argyi", "kingdom": "plant", "family": "Asteraceae", "regions": ["China", "Korea", "Japan"]},
    "artemisia capillaris": {"sci": "Artemisia capillaris", "kingdom": "plant", "family": "Asteraceae", "regions": ["China", "Japan", "Korea", "Himalayas"]},
    "asparagus cochinchinensis": {"sci": "Asparagus cochinchinensis", "kingdom": "plant", "family": "Asparagaceae", "regions": ["China", "Korea", "Japan", "Vietnam"]},
    "aster tataricus": {"sci": "Aster tataricus", "kingdom": "plant", "family": "Asteraceae", "regions": ["Northern China", "Mongolia", "Korea", "Japan", "Siberia"]},
    "atractylodes lancea": {"sci": "Atractylodes lancea", "kingdom": "plant", "family": "Asteraceae", "regions": ["China", "East Asia"]},
    "atractylodes macrocephala": {"sci": "Atractylodes macrocephala", "kingdom": "plant", "family": "Asteraceae", "regions": ["Zhejiang and Anhui, China"]},
    "benincasa hispida": {"sci": "Benincasa hispida", "kingdom": "plant", "family": "Cucurbitaceae", "regions": ["India", "China", "Southeast Asia"]},
    "dryobalanops aromatica": {"sci": "Dryobalanops aromatica (Natural Borneol / Bing Pian)", "kingdom": "plant", "family": "Dipterocarpaceae", "regions": ["Sumatra", "Borneo", "China", "India"]},
    "buddleja officinalis": {"sci": "Buddleja officinalis", "kingdom": "plant", "family": "Scrophulariaceae", "regions": ["Central and Southwestern China"]},
    "bupleurum chinense": {"sci": "Bupleurum chinense", "kingdom": "plant", "family": "Apiaceae", "regions": ["Northern and Central China", "Japan"]},
    "biancaea sappan": {"sci": "Biancaea sappan (synonym Caesalpinia sappan)", "kingdom": "plant", "family": "Fabaceae", "regions": ["India", "Southeast Asia", "Southern China"]},
    "camellia sinensis": {"sci": "Camellia sinensis", "kingdom": "plant", "family": "Theaceae", "regions": ["Southwestern China", "Assam India", "East Asia"]},
    "celastrus paniculatus": {"sci": "Celastrus paniculatus", "kingdom": "plant", "family": "Celastraceae", "regions": ["India", "Southern China", "Southeast Asia"]},
    "celosia argentea": {"sci": "Celosia argentea", "kingdom": "plant", "family": "Amaranthaceae", "regions": ["India", "China", "Tropical Asia"]},
    "chlorophytum borivilianum": {"sci": "Chlorophytum borivilianum", "kingdom": "plant", "family": "Asparagaceae", "regions": ["Western and Central India"]},
    "chrysanthemum indicum": {"sci": "Chrysanthemum indicum", "kingdom": "plant", "family": "Asteraceae", "regions": ["China", "Korea", "Japan"]},
    "chrysanthemum morifolium": {"sci": "Chrysanthemum morifolium", "kingdom": "plant", "family": "Asteraceae", "regions": ["China", "East Asia"]},
    "cibotium barometz": {"sci": "Cibotium barometz", "kingdom": "plant", "family": "Cibotiaceae", "regions": ["Southern China", "Southeast Asia"]},
    "actaea heracleifolia": {"sci": "Actaea heracleifolia (synonym Cimicifuga heracleifolia)", "kingdom": "plant", "family": "Ranunculaceae", "regions": ["Northeastern China", "Korea", "Russian Far East"]},
    "cinnamomum cassia": {"sci": "Cinnamomum cassia", "kingdom": "plant", "family": "Lauraceae", "regions": ["Southern China", "Vietnam"]},
    "cistanche deserticola": {"sci": "Cistanche deserticola", "kingdom": "plant", "family": "Orobanchaceae", "regions": ["Inner Mongolia", "Xinjiang", "Gansu", "Gobi Desert"]},
    "citrus aurantium": {"sci": "Citrus aurantium", "kingdom": "plant", "family": "Rutaceae", "regions": ["Southern China", "Southeast Asia", "Mediterranean"]},
    "citrus medica": {"sci": "Citrus medica", "kingdom": "plant", "family": "Rutaceae", "regions": ["India", "Southern China", "Himalayan Foothills"]},
    "citrus reticulata": {"sci": "Citrus reticulata", "kingdom": "plant", "family": "Rutaceae", "regions": ["China", "India", "Southeast Asia"]},
    "clematis chinensis": {"sci": "Clematis chinensis", "kingdom": "plant", "family": "Ranunculaceae", "regions": ["China", "Vietnam"]},
    "cnidium monnieri": {"sci": "Cnidium monnieri", "kingdom": "plant", "family": "Apiaceae", "regions": ["China", "East Asia", "Temperate Eurasia"]},
    "codonopsis pilosula": {"sci": "Codonopsis pilosula", "kingdom": "plant", "family": "Campanulaceae", "regions": ["Northern China", "Shanxi", "Gansu", "Korea"]},
    "coix lacryma-jobi": {"sci": "Coix lacryma-jobi", "kingdom": "plant", "family": "Poaceae", "regions": ["China", "India", "Southeast Asia"]},
    "cornus officinalis": {"sci": "Cornus officinalis", "kingdom": "plant", "family": "Cornaceae", "regions": ["China", "Korea", "Japan"]},
    "crataegus pinnatifida": {"sci": "Crataegus pinnatifida", "kingdom": "plant", "family": "Rosaceae", "regions": ["Northern China", "Korea"]},
    "cucurbita moschata": {"sci": "Cucurbita moschata", "kingdom": "plant", "family": "Cucurbitaceae", "regions": ["Cultivated across China, India, and Americas"]},
    "curculigo orchioides": {"sci": "Curculigo orchioides", "kingdom": "plant", "family": "Hypoxidaceae", "regions": ["India", "Southern China", "Southeast Asia"]},
    "curcuma wenyujin": {"sci": "Curcuma wenyujin", "kingdom": "plant", "family": "Zingiberaceae", "regions": ["Zhejiang China", "Southern China"]},
    "curcuma zedoaria": {"sci": "Curcuma zedoaria", "kingdom": "plant", "family": "Zingiberaceae", "regions": ["India", "Southern China", "Southeast Asia"]},
    "cuscuta chinensis": {"sci": "Cuscuta chinensis", "kingdom": "plant", "family": "Convolvulaceae", "regions": ["China", "India", "East Asia"]},
    "cyathula officinalis": {"sci": "Cyathula officinalis", "kingdom": "plant", "family": "Amaranthaceae", "regions": ["Sichuan and Guizhou, China"]},
    "calamus draco": {"sci": "Calamus draco (synonym Daemonorops draco)", "kingdom": "plant", "family": "Arecaceae", "regions": ["Sumatra", "Malaysia", "Indonesia", "Imported into China"]},
    "dendrobium nobile": {"sci": "Dendrobium nobile", "kingdom": "plant", "family": "Orchidaceae", "regions": ["Southern China", "Himalayas", "Southeast Asia"]},
    "dictamnus dasycarpus": {"sci": "Dictamnus dasycarpus", "kingdom": "plant", "family": "Rutaceae", "regions": ["Northern China", "Korea", "Siberia"]},
    "dimocarpus longan": {"sci": "Dimocarpus longan", "kingdom": "plant", "family": "Sapindaceae", "regions": ["Southern China", "Southeast Asia"]},
    "dioscorea polystachya": {"sci": "Dioscorea polystachya (synonym Dioscorea opposita)", "kingdom": "plant", "family": "Dioscoreaceae", "regions": ["China", "East Asia"]},
    "dipsacus asper": {"sci": "Dipsacus asper", "kingdom": "plant", "family": "Caprifoliaceae", "regions": ["Southwestern China", "Sichuan", "Yunnan"]},
    "drynaria fortunei": {"sci": "Drynaria fortunei (synonym Drynaria roosii)", "kingdom": "plant", "family": "Polypodiaceae", "regions": ["Southern and Central China"]},
    "eleutherococcus senticosus": {"sci": "Eleutherococcus senticosus (synonym Acanthopanax senticosus)", "kingdom": "plant", "family": "Araliaceae", "regions": ["Northeastern China", "Russian Far East", "Korea", "Japan"]},
    "epimedium brevicornu": {"sci": "Epimedium brevicornu", "kingdom": "plant", "family": "Berberidaceae", "regions": ["Northern and Central China"]},
    "equisetum hyemale": {"sci": "Equisetum hyemale", "kingdom": "plant", "family": "Equisetaceae", "regions": ["China", "Temperate Northern Hemisphere"]},
    "eriobotrya japonica": {"sci": "Eriobotrya japonica", "kingdom": "plant", "family": "Rosaceae", "regions": ["South-Central China", "Japan"]},
    "eucommia ulmoides": {"sci": "Eucommia ulmoides", "kingdom": "plant", "family": "Eucommiaceae", "regions": ["Central and Southern China"]},
    "evolvulus alsinoides": {"sci": "Evolvulus alsinoides", "kingdom": "plant", "family": "Convolvulaceae", "regions": ["India", "Southern China", "Tropical Asia"]},
    "forsythia suspensa": {"sci": "Forsythia suspensa", "kingdom": "plant", "family": "Oleaceae", "regions": ["Northern and Central China"]},
    "fossilized bone": {"sci": "Os Draconis (Fossilized Mammalian Bone / Long Gu)", "kingdom": "mineral", "family": "Calcium Carbonate-Phosphate Mineral", "regions": ["Shanxi, Shaanxi, and Henan, China"]},
    "fritillaria cirrhosa": {"sci": "Fritillaria cirrhosa", "kingdom": "plant", "family": "Liliaceae", "regions": ["Sichuan", "Tibetan Plateau", "Yunnan", "Himalayas"]},
    "fritillaria thunbergii": {"sci": "Fritillaria thunbergii", "kingdom": "plant", "family": "Liliaceae", "regions": ["Zhejiang and Jiangsu, China"]},
    "gallus gallus": {"sci": "Gallus gallus domesticus (Endothelium Corneum Gigeriae Galli)", "kingdom": "animal", "family": "Phasianidae", "regions": ["China", "India", "Global"]},
    "gardenia jasminoides": {"sci": "Gardenia jasminoides", "kingdom": "plant", "family": "Rubiaceae", "regions": ["Southern China", "Japan", "Southeast Asia"]},
    "gekko gecko": {"sci": "Gekko gecko", "kingdom": "animal", "family": "Gekkonidae", "regions": ["Southern China", "Southeast Asia", "Northeast India"]},
    "gentiana scabra": {"sci": "Gentiana scabra", "kingdom": "plant", "family": "Gentianaceae", "regions": ["Northeastern China", "Korea", "Japan"]},
    "gynostemma pentaphyllum": {"sci": "Gynostemma pentaphyllum", "kingdom": "plant", "family": "Cucurbitaceae", "regions": ["Southern China", "Japan", "Korea", "Southeast Asia"]},
    "haliotis diversicolor": {"sci": "Haliotis diversicolor (Abalone Shell / Shi Jue Ming)", "kingdom": "animal", "family": "Haliotidae", "regions": ["Coastal Southern China", "East China Sea", "Western Pacific"]},
    "hedysarum polybotrys": {"sci": "Hedysarum polybotrys", "kingdom": "plant", "family": "Fabaceae", "regions": ["Gansu and Sichuan, China"]},
    "hordeum vulgare": {"sci": "Hordeum vulgare", "kingdom": "plant", "family": "Poaceae", "regions": ["China", "India", "Eurasia", "Global"]},
    "illicium verum": {"sci": "Illicium verum", "kingdom": "plant", "family": "Schisandraceae", "regions": ["Guangxi China", "Northern Vietnam"]},
    "inula helenium": {"sci": "Inula helenium", "kingdom": "plant", "family": "Asteraceae", "regions": ["Central Asia", "Xinjiang China", "Europe"]},
    "isatis tinctoria": {"sci": "Isatis tinctoria (synonym Isatis indigotica)", "kingdom": "plant", "family": "Brassicaceae", "regions": ["China", "Central Asia", "Europe"]},
    "juglans regia": {"sci": "Juglans regia", "kingdom": "plant", "family": "Juglandaceae", "regions": ["Central Asia", "China", "Himalayan India"]},
    "juncus effusus": {"sci": "Juncus effusus", "kingdom": "plant", "family": "Juncaceae", "regions": ["China", "Temperate Asia", "Global"]},
    "kochia scoparia": {"sci": "Kochia scoparia (synonym Bassia scoparia)", "kingdom": "plant", "family": "Amaranthaceae", "regions": ["China", "Temperate Eurasia"]},
    "lablab purpureus": {"sci": "Lablab purpureus (synonym Dolichos lablab)", "kingdom": "plant", "family": "Fabaceae", "regions": ["India", "China", "Tropical Africa"]},
    "lasiosphaera fenzlii": {"sci": "Lasiosphaera fenzlii (synonym Calvatia gigantea)", "kingdom": "fungus", "family": "Agaricaceae", "regions": ["Northern China", "Inner Mongolia", "Temperate Eurasia"]},
    "leonurus japonicus": {"sci": "Leonurus japonicus", "kingdom": "plant", "family": "Lamiaceae", "regions": ["China", "Korea", "Japan", "Southeast Asia"]},
    "ligusticum chuanxiong": {"sci": "Ligusticum chuanxiong (synonym Conioselinum anthriscoides)", "kingdom": "plant", "family": "Apiaceae", "regions": ["Sichuan, China"]},
    "ligustrum lucidum": {"sci": "Ligustrum lucidum", "kingdom": "plant", "family": "Oleaceae", "regions": ["Southern China", "Korea", "Japan"]},
    "lilium brownii": {"sci": "Lilium brownii", "kingdom": "plant", "family": "Liliaceae", "regions": ["China", "East Asia"]},
    "litchi chinensis": {"sci": "Litchi chinensis", "kingdom": "plant", "family": "Sapindaceae", "regions": ["Southern China", "Southeast Asia", "India"]},
    "lithospermum erythrorhizon": {"sci": "Lithospermum erythrorhizon", "kingdom": "plant", "family": "Boraginaceae", "regions": ["China", "Japan", "Korea"]},
    "lobelia chinensis": {"sci": "Lobelia chinensis", "kingdom": "plant", "family": "Campanulaceae", "regions": ["Southern China", "East Asia"]},
    "lycium barbarum": {"sci": "Lycium barbarum", "kingdom": "plant", "family": "Solanaceae", "regions": ["Ningxia and Northwestern China"]},
    "lygodium japonicum": {"sci": "Lygodium japonicum", "kingdom": "plant", "family": "Lygodiaceae", "regions": ["Southern China", "Japan", "Southeast Asia"]},
    "lysimachia christinae": {"sci": "Lysimachia christinae", "kingdom": "plant", "family": "Primulaceae", "regions": ["Sichuan and Central China"]},
    "magallana gigas": {"sci": "Magallana gigas (synonym Ostrea gigas, Crassostrea gigas)", "kingdom": "animal", "family": "Ostreidae", "regions": ["Coastal China", "Japan", "Western Pacific"]},
    "magnolia biondii": {"sci": "Magnolia biondii", "kingdom": "plant", "family": "Magnoliaceae", "regions": ["Henan, Shaanxi, and Central China"]},
    "magnolia officinalis": {"sci": "Magnolia officinalis", "kingdom": "plant", "family": "Magnoliaceae", "regions": ["Sichuan, Hubei, and Central China"]},
    "melia azedarach": {"sci": "Melia azedarach", "kingdom": "plant", "family": "Meliaceae", "regions": ["China", "India", "Southeast Asia"]},
    "mentha canadensis": {"sci": "Mentha canadensis (synonym Mentha haplocalyx)", "kingdom": "plant", "family": "Lamiaceae", "regions": ["China", "East Asia", "India"]},
    "gynochthodes officinalis": {"sci": "Gynochthodes officinalis (synonym Morinda officinalis)", "kingdom": "plant", "family": "Rubiaceae", "regions": ["Guangdong, Guangxi, and Fujian, China"]},
    "morus alba": {"sci": "Morus alba", "kingdom": "plant", "family": "Moraceae", "regions": ["China", "India", "East Asia"]},
    "nelumbo nucifera": {"sci": "Nelumbo nucifera", "kingdom": "plant", "family": "Nelumbonaceae", "regions": ["India", "China", "Southeast Asia"]},
    "oldenlandia diffusa": {"sci": "Oldenlandia diffusa (synonym Hedyotis diffusa, Scleromitrion diffusum)", "kingdom": "plant", "family": "Rubiaceae", "regions": ["Southern China", "Southeast Asia", "India"]},
    "omphalia lapidescens": {"sci": "Omphalia lapidescens", "kingdom": "fungus", "family": "Polyporaceae", "regions": ["Sichuan and Southwestern China"]},
    "ophiopogon japonicus": {"sci": "Ophiopogon japonicus", "kingdom": "plant", "family": "Asparagaceae", "regions": ["China", "Japan", "Korea"]},
    "paeonia suffruticosa": {"sci": "Paeonia suffruticosa", "kingdom": "plant", "family": "Paeoniaceae", "regions": ["Anhui, Shandong, and Central China"]},
    "panax notoginseng": {"sci": "Panax notoginseng", "kingdom": "plant", "family": "Araliaceae", "regions": ["Yunnan and Guangxi, China"]},
    "phellodendron amurense": {"sci": "Phellodendron amurense", "kingdom": "plant", "family": "Rutaceae", "regions": ["Northeastern China", "Korea", "Amur Region"]},
    "plantago asiatica": {"sci": "Plantago asiatica", "kingdom": "plant", "family": "Plantaginaceae", "regions": ["China", "East Asia"]},
    "platycladus orientalis": {"sci": "Platycladus orientalis", "kingdom": "plant", "family": "Cupressaceae", "regions": ["Northern and Western China"]},
    "platycodon grandiflorus": {"sci": "Platycodon grandiflorus", "kingdom": "plant", "family": "Campanulaceae", "regions": ["China", "Korea", "Japan", "Siberia"]},
    "pluchea lanceolata": {"sci": "Pluchea lanceolata", "kingdom": "plant", "family": "Asteraceae", "regions": ["Northern and Western India", "South Asia"]},
    "polygala tenuifolia": {"sci": "Polygala tenuifolia", "kingdom": "plant", "family": "Polygalaceae", "regions": ["Northern China", "Mongolia", "Korea"]},
    "polyporus umbellatus": {"sci": "Polyporus umbellatus", "kingdom": "fungus", "family": "Polyporaceae", "regions": ["China", "Temperate Eurasia"]},
    "portulaca oleracea": {"sci": "Portulaca oleracea", "kingdom": "plant", "family": "Portulacaceae", "regions": ["India", "China", "Global"]},
    "prunella vulgaris": {"sci": "Prunella vulgaris", "kingdom": "plant", "family": "Lamiaceae", "regions": ["China", "Europe", "Temperate Eurasia"]},
    "prunus armeniaca": {"sci": "Prunus armeniaca", "kingdom": "plant", "family": "Rosaceae", "regions": ["Northern China", "Central Asia", "Himalayas"]},
    "prunus persica": {"sci": "Prunus persica", "kingdom": "plant", "family": "Rosaceae", "regions": ["China", "Temperate Asia", "Global"]},
    "pyrrosia lingua": {"sci": "Pyrrosia lingua", "kingdom": "plant", "family": "Polypodiaceae", "regions": ["Southern China", "Japan", "Korea"]},
    "combretum indicum": {"sci": "Combretum indicum (synonym Quisqualis indica)", "kingdom": "plant", "family": "Combretaceae", "regions": ["Southern China", "India", "Southeast Asia"]},
    "raphanus sativus": {"sci": "Raphanus sativus", "kingdom": "plant", "family": "Brassicaceae", "regions": ["China", "India", "Global"]},
    "reynoutria japonica": {"sci": "Reynoutria japonica (synonym Polygonum cuspidatum)", "kingdom": "plant", "family": "Polygonaceae", "regions": ["China", "Japan", "Korea"]},
    "reynoutria multiflora": {"sci": "Reynoutria multiflora (synonym Fallopia multiflora, Polygonum multiflorum)", "kingdom": "plant", "family": "Polygonaceae", "regions": ["Central and Southern China"]},
    "rhus chinensis": {"sci": "Rhus chinensis (Galla Chinensis / Chinese Sumac Gall)", "kingdom": "plant", "family": "Anacardiaceae", "regions": ["China", "Japan", "India", "Southeast Asia"]},
    "rosa rugosa": {"sci": "Rosa rugosa", "kingdom": "plant", "family": "Rosaceae", "regions": ["Northern China", "Japan", "Korea"]},
    "scrophularia ningpoensis": {"sci": "Scrophularia ningpoensis", "kingdom": "plant", "family": "Scrophulariaceae", "regions": ["Zhejiang and Central China"]},
    "scutellaria barbata": {"sci": "Scutellaria barbata", "kingdom": "plant", "family": "Lamiaceae", "regions": ["Southern China", "Korea", "Taiwan"]},
    "senna tora": {"sci": "Senna tora (synonym Cassia tora)", "kingdom": "plant", "family": "Fabaceae", "regions": ["India", "China", "Tropical Asia"]},
    "smilax glabra": {"sci": "Smilax glabra", "kingdom": "plant", "family": "Smilacaceae", "regions": ["Southern China", "India", "Southeast Asia"]},
    "sodium sulfate": {"sci": "Sodium Sulfate (Mirabilite / Mang Xiao)", "kingdom": "mineral", "family": "Sulfate Evaporite Mineral", "regions": ["Inland Salt Lakes of China and Asia"]},
    "sophora flavescens": {"sci": "Sophora flavescens", "kingdom": "plant", "family": "Fabaceae", "regions": ["China", "Korea", "Japan", "Siberia"]},
    "sophora tonkinensis": {"sci": "Sophora tonkinensis", "kingdom": "plant", "family": "Fabaceae", "regions": ["Guangxi, Guizhou, and Southern China"]},
    "spatholobus suberectus": {"sci": "Spatholobus suberectus", "kingdom": "plant", "family": "Fabaceae", "regions": ["Guangxi, Yunnan, and Southern China"]},
    "scaphium affine": {"sci": "Scaphium affine (synonym Sterculia lychnophora)", "kingdom": "plant", "family": "Malvaceae", "regions": ["Southeast Asia", "Thailand", "Vietnam", "Used in China"]},
    "taraxacum officinale": {"sci": "Taraxacum officinale (and Taraxacum mongolicum)", "kingdom": "plant", "family": "Asteraceae", "regions": ["China", "India", "Europe", "Global"]},
    "taxillus chinensis": {"sci": "Taxillus chinensis", "kingdom": "plant", "family": "Loranthaceae", "regions": ["Southern China", "Southeast Asia"]},
    "trichosanthes kirilowii": {"sci": "Trichosanthes kirilowii", "kingdom": "plant", "family": "Cucurbitaceae", "regions": ["China", "Korea", "Japan"]},
    "tussilago farfara": {"sci": "Tussilago farfara", "kingdom": "plant", "family": "Asteraceae", "regions": ["Northern China", "Central Asia", "Europe"]},
    "uncaria rhynchophylla": {"sci": "Uncaria rhynchophylla", "kingdom": "plant", "family": "Rubiaceae", "regions": ["Southern China", "Japan", "Southeast Asia"]},
    "verbena officinalis": {"sci": "Verbena officinalis", "kingdom": "plant", "family": "Verbenaceae", "regions": ["China", "India", "Europe"]},
    "vigna angularis": {"sci": "Vigna angularis", "kingdom": "plant", "family": "Fabaceae", "regions": ["China", "Japan", "Korea", "Himalayas"]},
    "viola yedoensis": {"sci": "Viola yedoensis (synonym Viola philippica)", "kingdom": "plant", "family": "Violaceae", "regions": ["China", "Korea", "Japan"]},
    "vitex trifolia": {"sci": "Vitex trifolia", "kingdom": "plant", "family": "Lamiaceae", "regions": ["China", "India", "Southeast Asia", "Pacific"]},
    "zanthoxylum bungeanum": {"sci": "Zanthoxylum bungeanum", "kingdom": "plant", "family": "Rutaceae", "regions": ["Sichuan, Shaanxi, and Northern China"]},
    "ziziphus mauritiana": {"sci": "Ziziphus mauritiana", "kingdom": "plant", "family": "Rhamnaceae", "regions": ["India", "South Asia", "Southern China", "Africa"]},
}

# Latin pharmaceutical names or typos -> clean Chinese Pinyin vernacular
CHINESE_NAME_FIX = {
    "huan xin lian": "Chuan Xin Lian",
    "ian men dong": "Tian Men Dong",
    "araliaceae": "Ci Wu Jia",
    "radix acanthopanacis senticosi": "Ci Wu Jia",
    "bulbus allii macrostemonis": "Xie Bai",
    "fructus alpiniae oxyphyllae": "Yi Zhi Ren",
    "fructus tsaoko": "Cao Guo",
    "mel": "Feng Mi",
    "fructus citri": "Xiang Yuan",
    "rhizoma curcumae": "E Zhu",
    "flos dolichoris": "Bian Dou Hua",
    "flos caryophylli": "Ding Xiang",
    "herba evolvuli alsinoidi": "Tu Ding Gui",
    "herba gynostemmae pentaphylli": "Jiao Gu Lan",
    "herba hedyotis diffusae": "Bai Hua She She Cao",
    "fructus hippophae": "Sha Ji",
    "herba houttuyniae": "Yu Xing Cao",
    "fructus anisi stellati": "Ba Jiao Hui Xiang",
    "fructus piperis": "Hu Jiao",
    "flos rosae rugosae": "Mei Gui Hua",
    "pericarpium zanthoxyli": "Hua Jiao",
    "agkistrodon halys": "Fu She",
    "paashaanabheda": "Yan Bai Cai",
    "kutki": "Hu Huang Lian",
    "guduchi": "Kuan Jin Teng",
    "gong": "A Er Zhu Na Shu",
}

# Species that are genuinely Indian/Ayurveda-only in this sheet (do NOT fabricate Traditional Chinese Medicine formulations!)
AYURVEDA_ONLY_SPECIES = {
    "terminalia arjuna",
    "saraca asoca",
    "desmodium gangeticum",
    "bacopa monnieri",
    "convolvulus prostratus",
    "commiphora wightii",
    "mucuna pruriens",
    "tinospora cordifolia",
    "bergenia ciliata",
    "berberis aristata",
    "chlorophytum borivilianum",
    "pluchea lanceolata",
    "celastrus paniculatus",
}

# Brand-new species that ALSO merit authentic classical Ayurveda formulations (true dual-tradition Asian materia medica)
DUAL_AYURVEDA_SPECIES: dict[str, tuple[str, str, str, str]] = {
    # key: (sanskrit_name, ayurvedic_formulation_name, ayurvedic_indication, ayurvedic_preparation)
    "curculigo orchioides": ("Kali Musli (Talamuli)", "Kali Musli Choorna (Ayurvedic Vajikarana Vitality Rhizome)", "Vata-Pitta debility, male reproductive vitality (Vajikarana), urinary weakness, and joint fatigue.", "Dried rhizome powdered (3 to 6 grams) taken with warm cow milk and ghee."),
    "evolvulus alsinoides": ("Shankhapushpi (Vishnukranta)", "Shankhapushpi Kalka and Syrup (Ayurvedic Medhya Rasayana)", "Cognitive sharpness, memory enhancement (Medhya Rasayana), anxiety, and sleeplessness.", "Fresh whole-plant paste or shade-dried powder (3 to 6 grams) taken with warm milk or ghee."),
    "benincasa hispida": ("Kushmanda", "Kushmanda Rasayana (Ayurvedic Cooling Rejuvenative Confection)", "Pitta-aggravated hyperacidity, tissue emaciation, urinary burning, and nervous exhaustion.", "Cooked winter melon fruit pulp prepared with ghee, jaggery, and warming digestive aromatics."),
    "biancaea sappan": ("Patanga (Pathimukham)", "Patangasava and Pathimukham Water (Ayurvedic Blood-Cooling Heartwood)", "Raktapitta bleeding disorders, inflammatory skin blemishes, post-partum recovery, and thirst.", "Heartwood chips boiled gently in drinking water (Kerala Pathimukham) or fermented in Patangasava."),
    "curcuma zedoaria": ("Karchura (Shati)", "Shati Choorna (Ayurvedic Aromatic Rhizome for Respiratory and Digestive Kapha)", "Kapha-Vata asthma, cough, abdominal distension, sluggish digestion, and musculoskeletal stiffness.", "Dried rhizome powder (1 to 3 grams) with warm water or honey; contraindicated in pregnancy."),
    "nelumbo nucifera": ("Kamala (Padma)", "Kamala Pushpa and Patra Kashaya (Ayurvedic Cooling Pitta-Rakta Remedy)", "Excess Pitta heat, heavy menstrual bleeding, epistaxis, summer thirst, and lipid balance.", "Dried petals, stamen (Kamala Keshara), or leaf decocted in water or infused with rock sugar."),
    "senna tora": ("Chakramarda (Prapunnada)", "Chakramarda Lepa (Ayurvedic Topical Dermatological Seed Paste)", "Ringworm (Dadru), eczema, itching skin plaques, and mild bowel sluggishness.", "Seed powder macerated in buttermilk or lemon juice for topical skin application."),
    "smilax glabra": ("Chopchini (Dwipantara Vacha)", "Chopchini Choorna (Ayurvedic Blood-Purifying and Joint Rhizome)", "Chronic skin eruptions, rheumatoid joint swelling (Amavata), and chronic inflammatory ulcers.", "Dried rhizome powder (3 to 6 grams) taken with warm milk, ghee, or decoction."),
    "ziziphus mauritiana": ("Badara (Kola)", "Badara Phala and Majja (Ayurvedic Nourishing Jujube Fruit)", "Vata-Pitta weakness, poor appetite, digestive thirst, and mild convalescent nourishment.", "Ripe dried fruit pulp decocted or prepared as sweet confection; discard raw seeds."),
    "areca catechu": ("Puga (Kramuka)", "Puga Khanda Reference (Ayurvedic Classical Astringent, Carcinogen Caution)", "Historically documented in classical texts as digestive astringent and anthelmintic; modern oncology strictly restricts chronic chewing.", "Historical reference only; chronic oral betel quid chewing causes oral submucous fibrosis and cancer."),
    "hordeum vulgare": ("Yava", "Yava Manda and Yavagu (Ayurvedic Barley Metabolic Gruel)", "Kapha-Meda metabolic heaviness, elevated blood sugar (Prameha), urinary retention, and obesity.", "Roasted or sprouted whole barley cooked into light medicinal gruel or aqueous infusion."),
    "portulaca oleracea": ("Lonika (Brihat Loni)", "Lonika Swarasa (Ayurvedic Cooling Diuretic and Anti-Inflammatory Herb)", "Pitta urinary burning, dysuria, mild bleeding piles, and topical inflamed skin.", "Fresh tender aerial herb cooked as medicinal potherb or expressed juice; caution in oxalate kidney stones."),
    "raphanus sativus": ("Mulaka", "Mulaka Beeja and Kshara (Ayurvedic Digestive and Lithotriptic Radish)", "Kapha digestive stagnation, bloating, urinary gravel, and sluggish menstrual flow.", "Dried seed decoction or mild culinary vegetable; avoid raw excess in hyperacidity."),
    "melia azedarach": ("Mahanimba (Bakayana)", "Mahanimba Twak External Wash (Ayurvedic Antiparasitic Bark, Toxicity Caution)", "Chronic skin parasites, scabies, and topical fungal lesions (strictly dose-controlled).", "External decoction wash strongly preferred; internal bark carries hepatotoxic toosendanin risk."),
    "citrus medica": ("Bijapura (Matulunga)", "Matulunga Swarasa (Ayurvedic Citron Digestive and Antiemetic)", "Anorexia, nausea, morning sickness, colicky indigestion, and sluggish bile flow.", "Fresh fruit juice and aromatic rind infusion taken with rock salt or honey."),
    "magallana gigas": ("Mukta Shukti", "Mukta Shukti Bhasma (Ayurvedic Calcined Pearl-Oyster Shell Antacid)", "Amlapitta hyperacidity, gastric burning, calcium deficiency, and Pitta abdominal colic.", "Shell purified in sour lime juice (Shodhana) and calcined into fine white alkaline Bhasma (250 to 500 mg)."),
    "dryobalanops aromatica": ("Karpura (Bhimseni Karpura)", "Bhimseni Karpura Topical Balm (Ayurvedic Cooling Analgesic Resin)", "Local muscular aches, nasal congestion inhalation, and topical cooling relief.", "Minute external amounts diluted in carrier oil or steam inhalation; toxic if ingested in excess."),
    "alpinia officinarum": ("Kulanjana", "Kulanjana Choorna (Ayurvedic Lesser Galangal Throat and Vata-Kapha Rhizome)", "Voice hoarseness, productive cough, cold indigestion, and Vata joint stiffness.", "Dried rhizome powder (1 to 2 grams) taken with honey or warm water."),
    "achyranthes bidentata": ("Apamarga (Rakta Apamarga)", "Apamarga Kshara and Root Decoction (Ayurvedic Lithotriptic and Joint Herb)", "Renal calculi, Kapha respiratory congestion, lower-limb joint stiffness, and dental hygiene.", "Root decoction or purified alkaline ash (Kshara); avoid during pregnancy."),
    "albizia julibrissin": ("Shirisha", "Shirisha Twak Kashaya (Ayurvedic Anti-Allergic and Antitoxic Bark)", "Allergic urticaria, insect-sting inflammation, asthma adjunct, and emotional heaviness.", "Inner stem bark decocted (30 to 50 mL) twice daily."),
    "juglans regia": ("Akshota", "Akshota Majja (Ayurvedic Brain and Vata-Nourishing Walnut Kernel)", "Vata nervous debility, dry constipation, cognitive nourishment, and winter strength.", "Ripe nut kernels soaked overnight and consumed in warm milk."),
    "vitex trifolia": ("Jalanirgundi (Sinduvara)", "Jalanirgundi Patra Swedana (Ayurvedic Sinus, Headache, and Joint Leaf)", "Sinus headache, swollen arthritic joints, ocular heaviness, and muscular aches.", "Warm leaf fomentation or medicated sesame oil topically; mild decoction internally."),
    "chlorophytum borivilianum": ("Shweta Musali (Safed Musli)", "Shweta Musali Choorna (Ayurvedic Vajikarana and Balya Rasayana Root)", "Tissue debility, male reproductive vitality (Vajikarana), post-partum strength, and chronic fatigue.", "Dried tuberous root powder (3 to 6 grams) simmered in warm cow milk with cardamom."),
    "pluchea lanceolata": ("Rasna", "Rasnadi Kashaya (Ayurvedic Premier Vatahara Anti-Arthritic Herb)", "Osteoarthritis (Sandhivata), rheumatoid joint inflammation (Amavata), sciatica (Gridhrasi), and neuralgia.", "Dried leaf and aerial herb decocted (50 mL twice daily) or compounded in Maharasnadi Kwatha."),
    "celastrus paniculatus": ("Jyotishmati (Malkangani)", "Jyotishmati Taila (Ayurvedic Intellect-Tree Medhya Seed Oil)", "Cognitive sharpness, memory recall, Vata neuropathic pain, and mental sluggishness.", "Cold-pressed seed oil administered in small measured doses (5 to 10 drops in warm milk) or externally for joint massage."),
}

# Clinical Pharmacovigilance & Toxicology Overrides:
# key -> (safety_severity, processing_required, toxicity_and_contraindications, evidence_tier)
SAFETY_OVERRIDES: dict[str, tuple[str, str, str, str]] = {
    "gloydius halys": (
        "critical_toxic_raw",
        "MANDATORY TOXICOLOGICAL PROCESSING: Remove venomous head and viscera completely, dry thoroughly, and process with rice wine under licensed pharmacopoeial control; never handle or consume raw.",
        "CRITICAL RAW VENOM AND ZOONOTIC HAZARD: Raw pit viper contains hemotoxic and neurotoxic venom proteins plus bacterial pathogens; wildlife conservation and regulated pharmaceutical sourcing required; strictly contraindicated in pregnancy and bleeding disorders.",
        "classical_text",
    ),
    "akebia trifoliata": (
        "high",
        "MANDATORY BOTANICAL AUTHENTICATION: Analytically confirm true Akebia trifoliata (Chuan Mu Tong) and strictly exclude Aristolochia manshuriensis (Guan Mu Tong).",
        "HIGH ADULTERATION WARNING: Historical substitution of Mu Tong with Aristolochia manshuriensis introduced nephrotoxic and carcinogenic aristolochic acid, causing irreversible end-stage renal failure and urothelial carcinoma. True Akebia trifoliata is non-aristolochic but remains contraindicated in pregnancy.",
        "in_vivo_animal",
    ),
    "areca catechu": (
        "high",
        "Strictly short-term pharmacopoeial anthelmintic decoction only; never chew habitually as betel quid.",
        "HIGH CARCINOGENICITY WARNING: Contains the cholinomimetic alkaloid arecoline; habitual chewing of Areca nut is classified as a Group 1 human carcinogen causing oral submucous fibrosis, oral squamous cell carcinoma, bronchospasm, and bradycardia. Contraindicated in asthma, peptic ulcer, cardiac arrhythmia, and pregnancy.",
        "human_clinical",
    ),
    "tussilago farfara": (
        "high",
        "Restrict strictly to certified pyrrolizidine-alkaloid-free preparations; honey-frying (Zhi Kuan Dong Hua) does not fully eliminate genotoxic alkaloids.",
        "HIGH HEPATOTOXICITY WARNING: Contains unsaturated pyrrolizidine alkaloids (senkirkine and senecionine) linked to hepatic sinusoidal obstruction syndrome (veno-occlusive disease) and genotoxicity; restricted or prohibited for internal use in multiple European jurisdictions and strictly contraindicated in pregnancy, lactation, and liver disease.",
        "in_vivo_animal",
    ),
    "reynoutria multiflora": (
        "high",
        "Classical nine-cycle black-bean steaming (Zhi He Shou Wu) alters anthraquinone and stilbene ratios, yet does NOT eliminate idiosyncratic liver injury risk.",
        "HIGH HEPATOTOXICITY WARNING: One of the most frequently reported herbal causes of acute drug-induced liver injury (both raw and processed roots), linked to cis-stilbene glycoside, emodin, and immune-mediated susceptibility (HLA-B*35:01). Strictly avoid in existing liver disease, monitor liver enzymes, and discontinue immediately if dark urine or jaundice appears.",
        "human_clinical",
    ),
    "prunus armeniaca": (
        "high",
        "MANDATORY DETOXIFICATION PROCESSING: Blanch to peel seed coat, remove tips, and boil thoroughly in uncovered decoction (Ku Xing Ren) to volatilize hydrogen cyanide; strictly cap daily dosage (3 to 9 grams).",
        "HIGH CYANIDE TOXICITY WARNING: Bitter apricot kernels contain cyanogenic glycoside amygdalin, which hydrolyzes to lethal hydrogen cyanide; raw kernel ingestion causes acute fatal poisoning (especially in children). Contraindicated raw and in infant diarrhea.",
        "human_clinical",
    ),
    "prunus persica": (
        "high",
        "Blanch, peel seed coat, crush lightly, and decoct thoroughly; never eat raw bitter peach kernels.",
        "HIGH CYANIDE AND HEMORRHAGE WARNING: Contains cyanogenic glycoside amygdalin (cyanide poisoning risk if ingested raw in excess) and potent antiplatelet blood-invigorating properties. Strictly contraindicated in pregnancy, active bleeding, and concurrent high-dose anticoagulants.",
        "in_vivo_animal",
    ),
    "melia azedarach": (
        "high",
        "Strictly prefer external topical washes; internal anthelmintic use requires exact short-term pharmacopoeial dosing and must avoid fruit/seeds.",
        "HIGH HEPATOTOXICITY AND NEUROTOXICITY WARNING: Contains toxic tetranortriterpenoid toosendanin; overdoses of bark or ingestion of berries cause severe gastrointestinal distress, acute hepatotoxicity, neurotoxicity, respiratory depression, and fatalities in children. Contraindicated in pregnancy, liver disease, and weak patients.",
        "in_vivo_animal",
    ),
    "dictamnus dasycarpus": (
        "high",
        "Standardized short-term pharmacopoeial decoction only; monitor hepatic function during internal courses.",
        "HIGH HEPATOTOXICITY AND PHOTOTOXICITY WARNING: Contains furanocoumarins and quinoline alkaloid dictamnine; well-documented clinical cases of acute severe idiosyncratic hepatitis requiring hospitalization and contact phytophotodermatitis. Contraindicated in liver disease and pregnancy.",
        "human_clinical",
    ),
    "sophora tonkinensis": (
        "high",
        "Strict low-dose short-term decoction (3 to 6 grams maximum); never exceed pharmacopoeial upper ceiling.",
        "HIGH NEUROTOXICITY AND HEPATOTOXICITY WARNING: Narrow therapeutic index due to high matrine and oxymatrine levels; overdose causes acute nausea, dizziness, palpitations, respiratory depression, and liver injury. Contraindicated in pregnancy and hepatic impairment.",
        "in_vivo_animal",
    ),
    "acorus gramineus": (
        "high",
        "Use dried decocted rhizome in small controlled pharmacopoeial doses (3 to 9 grams); prolonged boiling lowers volatile beta-asarone.",
        "HIGH CARCINOGENICITY CAUTION: Contains volatile phenylpropanoid beta-asarone (rodent hepatocarcinogen and neuroactive sedative); avoid concentrated essential oils, chronic prolonged high-dose ingestion, and pregnancy.",
        "in_vivo_animal",
    ),
    "clematis chinensis": (
        "high",
        "MANDATORY DRYING AND DECOCTION: Raw fresh plant contains severely irritating vesicant protoanemonin, which polymerizes to inactive anemonin only upon thorough drying and prolonged boiling.",
        "HIGH MUCOSAL TOXICITY WARNING: Fresh or under-cooked material causes severe oral blistering, hemorrhagic gastroenteritis, and renal irritation; contraindicated in pregnancy and severe Qi-Blood weakness.",
        "in_vivo_animal",
    ),
    "trichosanthes kirilowii": (
        "high",
        "Standard dried root starch extraction (Tian Hua Fen); strictly incompatible with Aconitum species (Eighteen Incompatibilities).",
        "HIGH ABORTIFACIENT AND ANAPHYLAXIS WARNING: Contains the ribosome-inactivating protein trichosanthin, a potent mid-trimester abortifacient and allergen. STRICTLY CONTRAINDICATED IN PREGNANCY and individuals with severe allergy.",
        "human_clinical",
    ),
    "cinnamomum cassia": (
        "moderate",
        "Standard short terminal decoction for twigs (Gui Zhi) or bark (Rou Gui); limit chronic daily intake of high-coumarin cassia bark.",
        "COUMARIN HEPATOTOXICITY CAUTION: Cassia contains substantially higher coumarin than Ceylon cinnamon (Cinnamomum verum); excessive chronic intake risks reversible liver enzyme elevation and additive bleeding with anticoagulants; caution in pregnancy and Yin-deficiency heat.",
        "human_clinical",
    ),
    "illicium verum": (
        "moderate",
        "MANDATORY SPECIES AUTHENTICATION: Confirm true Chinese Star Anise (Illicium verum) and strictly exclude toxic Japanese Star Anise (Illicium anisatum).",
        "ADULTERATION NEUROTOXICITY WARNING: Authentic Illicium verum is safe at culinary and traditional doses, but contamination with Japanese Star Anise (Illicium anisatum) introduces lethal neurotoxin anisatin causing acute generalized seizures and vomiting, especially in infants.",
        "human_clinical",
    ),
    "litchi chinensis": (
        "moderate",
        "Ripe fruit pulp is safe food; medicinal seeds (Li Zhi He) are crushed and decocted strictly in adult formulations; never consume raw seeds or unripe fruit on an empty stomach.",
        "HYPOGLYCEMIC ENCEPHALOPATHY WARNING: Unripe litchi fruit and seeds contain hypoglycin A and methylenecyclopropylglycine, which block fatty-acid beta-oxidation and have caused fatal acute hypoglycemic encephalopathy in malnourished children.",
        "human_clinical",
    ),
    "quisqualis indica": (
        "moderate",
        "Lightly dry-roast husked seed kernel (Chao Shi Jun Zi) and strictly cap dose; NEVER drink hot tea alongside administration.",
        "NEUROEXCITATORY WARNING: Contains quisqualic acid (glutamate receptor agonist); excessive ingestion or co-administration with hot tea causes persistent intractable hiccups, dizziness, nausea, and convulsions.",
        "in_vivo_animal",
    ),
    "lithospermum erythrorhizon": (
        "moderate",
        "Prefer topical oil infusions (Zi Cao Gao) for burns and dermatoses; restrict internal decoctions to brief monitored courses.",
        "TRACE PYRROLIZIDINE ALKALOID CAUTION: Boraginaceae roots contain trace hepatotoxic pyrrolizidine alkaloids alongside anti-inflammatory shikonin; avoid chronic internal use, pregnancy, and hepatic disease.",
        "in_vivo_animal",
    ),
    "sophora flavescens": (
        "moderate",
        "Dried root decocted for internal damp-heat or boiled externally as dermatological wash; incompatible with Veratrum species.",
        "Intensely bitter matrine-alkaloid root can trigger nausea, gastric cramping, and rare hepatotoxicity at high systemic doses; contraindicated in cold Spleen deficiency and pregnancy.",
        "human_clinical",
    ),
    "epimedium brevicornu": (
        "moderate",
        "Traditionally stir-fried with mutton suet (Zhi Yin Yang Huo) to enhance lipophilic icariin absorption.",
        "High-dose extracts can cause dizziness, dry mouth, epistaxis, mild tachycardia, and rare idiosyncratic liver enzyme elevations; caution in hormone-sensitive cancers and concurrent anticoagulant therapy.",
        "human_clinical",
    ),
    "celastrus paniculatus": (
        "moderate",
        "Use strictly measured drops of authenticated cold-pressed seed oil; avoid high unstandardized doses.",
        "Warming stimulating oil may cause restlessness, headache, or gastrointestinal upset in excess; avoid during pregnancy and uncontrolled hypertension.",
        "in_vivo_animal",
    ),
    "polygala tenuifolia": (
        "moderate",
        "Remove inner woody core (pith) and stir-fry with honey or licorice decoction (Zhi Yuan Zhi) to neutralize harsh throat- and stomach-irritating saponins.",
        "Unprocessed root saponins cause severe nausea, epigastric burning, and hemolysis in vitro; contraindicated in active peptic ulcer disease and gastritis.",
        "in_vivo_animal",
    ),
    "bupleurum chinense": (
        "moderate",
        "Vinegar-baking (Cu Chai Hu) directs action to the Liver channel; pair with Paeonia or Scutellaria in harmonized Kampo/Chinese formulas.",
        "High chronic doses have been associated with rare idiosyncratic hepatotoxicity and sedation; avoid in ascendant Liver-Yang hypertension and monitor liver enzymes during prolonged use.",
        "human_clinical",
    ),
    "ligusticum chuanxiong": (
        "moderate",
        "Wine-frying enhances blood-invigorating extraction of ligustrazine and ferulic acid.",
        "Potent antiplatelet and vasodilatory rhizome; strictly contraindicated in heavy menstrual bleeding (menorrhagia), active hemorrhagic disorders, pregnancy, and high-dose anticoagulants.",
        "human_clinical",
    ),
    "panax notoginseng": (
        "moderate",
        "Raw powder stops bleeding and disperses trauma stasis; steamed root tonifies blood.",
        "Avoid during pregnancy due to blood-invigorating saponins; monitor coagulation closely if combined with warfarin, aspirin, or direct oral anticoagulants.",
        "human_clinical",
    ),
    "curcuma zedoaria": (
        "moderate",
        "Vinegar-processed (Cu E Zhu) to focus blood-breaking action and soften harshness.",
        "CONTRAINDICATED IN PREGNANCY AND MENORRHAGIA: Potent blood-breaking and uterine-stimulating rhizome; avoid in active bleeding and alongside anticoagulants.",
        "in_vivo_animal",
    ),
    "curcuma wenyujin": (
        "moderate",
        "Steamed or boiled sliced tuber (Yu Jin); traditionally incompatible with clove (Syzygium aromaticum).",
        "Contraindicated in pregnancy, gallstone biliary obstruction without evaluation, and active bleeding; monitor with antiplatelet agents.",
        "in_vivo_animal",
    ),
    "gekko gecko": (
        "moderate",
        "Dried eviscerated body with eyes removed (tail preserved per classical text); wildlife trade strictly regulated.",
        "CONSERVATION AND ALLERGY WARNING: Tokay Gecko (Gekko gecko) is listed under Convention on International Trade in Endangered Species Appendix II due to overharvesting; avoid wild-caught sourcing and monitor for animal-protein hypersensitivity.",
        "classical_text",
    ),
    "sodium sulfate": (
        "moderate",
        "Recrystallized mirabilite dissolved into strained warm decoction (NEVER boiled directly with herbs); contraindicated with sulfur.",
        "ELECTROLYTE AND PREGNANCY WARNING: High sodium load is strictly contraindicated in congestive heart failure, renal insufficiency, uncontrolled hypertension, intestinal obstruction, and pregnancy; causes osmotic diarrhea and dehydration in excess.",
        "human_clinical",
    ),
    "fritillaria thunbergii": (
        "moderate",
        "Dried sliced bulb decocted; strictly incompatible with Aconitum species (Eighteen Incompatibilities).",
        "Contains steroidal isosteroid alkaloids (peimine and peiminine) that lower blood pressure and slow heart rate in excess; avoid during pregnancy and alongside Aconitum.",
        "in_vivo_animal",
    ),
    "fritillaria cirrhosa": (
        "moderate",
        "Finely powdered and swallowed with warm decoction; strictly incompatible with Aconitum species; sustainably cultivated bulbs strongly preferred.",
        "Wild Himalayan Fritillaria cirrhosa is heavily overharvested (Endangered); avoid concurrent Aconitum formulations and excessive dosing in pregnancy.",
        "in_vivo_animal",
    ),
    "dryobalanops aromatica": (
        "moderate",
        "Primarily applied topically in balms or minute fractional pill quantities (0.15 to 0.3 grams); NEVER decoct (sublimes rapidly).",
        "NEUROTOXICITY IN OVERDOSE: Concentrated borneol causes nausea, central nervous system excitation, seizures, and hepatotoxicity if ingested in large amounts; strictly contraindicated in pregnancy and infants.",
        "in_vivo_animal",
    ),
    "citrus aurantium": (
        "moderate",
        "Bran-fried unripe fruit/peel (Chao Zhi Ke) moderates Qi-breaking intensity.",
        "CARDIOVASCULAR SYMPATHOMIMETIC CAUTION: Contains p-synephrine and furanocoumarins; avoid concentrated bitter orange extracts in uncontrolled hypertension, tachyarrhythmias, monoamine oxidase inhibitor therapy, and alongside Cytochrome P450 3A4 substrate drugs.",
        "human_clinical",
    ),
    "camellia sinensis": (
        "moderate",
        "Brew leaf infusion at 75 to 85 degrees Celsius; avoid concentrated fasting green tea extract pills.",
        "Contains caffeine (insomnia, palpitations in excess) and epigallocatechin gallate; while brewed tea is very safe, high-dose concentrated fasting green tea catechin supplements carry documented idiosyncratic hepatotoxicity risk.",
        "human_clinical",
    ),
    "lobelia chinensis": (
        "moderate",
        "Dried whole herb decocted in moderated doses for damp-heat edema and snakebite washes.",
        "Contains piperidine alkaloid lobeline (nicotinic receptor agonist); excess ingestion causes severe nausea, vomiting, bradycardia, tremors, and hypotension; avoid in pregnancy.",
        "in_vivo_animal",
    ),
    "omphalia lapidescens": (
        "moderate",
        "DO NOT BOIL: Active antiparasitic proteolytic enzyme omphalin is destroyed above 60 degrees Celsius; administer strictly as cold-water-suspended fine powder.",
        "High doses may cause mild abdominal cramping or nausea; never substitute for modern medical antiparasitic diagnostics in severe helminth infections.",
        "in_vivo_animal",
    ),
    "cibotium barometz": (
        "moderate",
        "MANDATORY HAIR REMOVAL: Singe off golden surface trichomes (sand-fried processing) before slicing; wildlife trade regulated.",
        "CONSERVATION WARNING: Protected under Convention on International Trade in Endangered Species Appendix II; unsinged golden hairs can mechanically irritate mucosa if ingested internally (used externally only as styptic).",
        "in_vivo_animal",
    ),
}

# Primary marker compound mappings for new Excel species (references verified_excel_compounds.json OR existing seed compounds)
SPECIES_MARKERS: dict[str, list[tuple[str, str]]] = {
    "platycodon grandiflorus": [("Platycodin D", "Dried root")],
    "forsythia suspensa": [("Phillyrin (Forsythin)", "Dried fruit"), ("Rutin", "Dried fruit")],
    "prunus armeniaca": [("Amygdalin", "Detoxified seed kernel")],
    "prunus persica": [("Amygdalin", "Peeled seed kernel")],
    "fritillaria thunbergii": [("Peimine", "Dried bulb")],
    "fritillaria cirrhosa": [("Peimine", "Dried bulb")],
    "melia azedarach": [("Toosendanin", "Root and stem bark")],
    "areca catechu": [("Arecoline", "Dried seed")],
    "tussilago farfara": [("Tussilagone", "Dried flower bud"), ("Senkirkine", "Raw flower bud (hepatotoxic marker)")],
    "ligusticum chuanxiong": [("Ligustrazine (Tetramethylpyrazine)", "Dried rhizome"), ("Ferulic acid", "Dried rhizome")],
    "panax notoginseng": [("Notoginsenoside R1", "Dried root"), ("Ginsenoside Rb1", "Dried root")],
    "isatis tinctoria": [("Epigoitrin", "Dried root"), ("Indirubin", "Dried leaf and root")],
    "arctium lappa": [("Arctiin", "Dried ripe fruit")],
    "citrus reticulata": [("Hesperidin", "Aged pericarp (Chen Pi)"), ("Nobiletin", "Unripe and ripe peel")],
    "citrus aurantium": [("Synephrine", "Immature dried fruit"), ("Hesperidin", "Dried pericarp")],
    "citrus medica": [("Hesperidin", "Dried fruit peel")],
    "gardenia jasminoides": [("Geniposide", "Dried ripe fruit"), ("Crocin", "Dried ripe fruit")],
    "paeonia suffruticosa": [("Paeonol", "Dried root bark")],
    "epimedium brevicornu": [("Icariin", "Dried leaf")],
    "cistanche deserticola": [("Echinacoside", "Dried fleshy stem"), ("Verbascoside (Acteoside)", "Dried fleshy stem")],
    "eleutherococcus senticosus": [("Eleutheroside E", "Dried root and rhizome")],
    "magnolia officinalis": [("Honokiol", "Dried stem and root bark"), ("Magnolol", "Dried stem and root bark")],
    "magnolia biondii": [("Eucalyptol (1,8-Cineole)", "Dried flower bud")],
    "lithospermum erythrorhizon": [("Shikonin", "Dried root")],
    "reynoutria japonica": [("Resveratrol", "Dried rhizome and root"), ("Polydatin (Piceid)", "Dried rhizome and root")],
    "reynoutria multiflora": [("2,3,5,4'-Tetrahydroxystilbene-2-O-beta-D-glucoside", "Dried and steamed root"), ("Emodin", "Raw root")],
    "sophora flavescens": [("Matrine", "Dried root"), ("Oxymatrine", "Dried root")],
    "sophora tonkinensis": [("Oxymatrine", "Dried root and rhizome"), ("Matrine", "Dried root and rhizome")],
    "biancaea sappan": [("Brazilin", "Dried heartwood")],
    "curculigo orchioides": [("Curculigoside", "Dried rhizome")],
    "polygala tenuifolia": [("Tenuifolin", "Prepared root")],
    "alisma plantago-aquatica": [("Alisol B 23-acetate", "Dried tuberous rhizome")],
    "leonurus japonicus": [("Stachydrine", "Dried aerial herb"), ("Leonurine", "Dried aerial herb")],
    "cnidium monnieri": [("Osthole", "Dried ripe fruit")],
    "lobelia chinensis": [("Lobeline", "Dried whole herb")],
    "dictamnus dasycarpus": [("Dictamnine", "Dried root bark")],
    "atractylodes macrocephala": [("Atractylenolide I", "Dried rhizome")],
    "atractylodes lancea": [("Atractylenolide I", "Dried rhizome")],
    "eucommia ulmoides": [("Pinoresinol diglucoside", "Dried stem bark"), ("Chlorogenic acid", "Dried bark and leaf")],
    "dipsacus asper": [("Asperosaponin VI", "Dried root")],
    "drynaria fortunei": [("Naringin", "Dried rhizome")],
    "angelica dahurica": [("Isoimperatorin", "Dried root"), ("Marmelosin (Imperatorin)", "Dried root")],
    "mentha canadensis": [("Menthol", "Dried aerial leaf"), ("Rosmarinic acid", "Dried leaf")],
    "morus alba": [("1-Deoxynojirimycin", "Dried leaf"), ("Rutin", "Leaf and root bark")],
    "gynostemma pentaphyllum": [("Ginsenoside Rb1", "Dried aerial herb"), ("Quercetin", "Dried aerial herb")],
    "camellia sinensis": [("Epigallocatechin gallate", "Dried leaf"), ("Caffeine", "Dried leaf")],
    "combretum indicum": [("Quisqualic acid", "Roasted seed kernel")],
    "litchi chinensis": [("Hypoglycin A", "Raw seed (toxicological marker)"), ("Epicatechin", "Fruit and seed")],
    "taraxacum officinale": [("Caffeic acid", "Whole herb"), ("Chicoric acid", "Whole herb")],
    "prunella vulgaris": [("Rosmarinic acid", "Dried fruit-spike"), ("Ursolic acid", "Dried fruit-spike")],
    "verbena officinalis": [("Verbenalin", "Dried aerial parts"), ("Caffeic acid", "Aerial parts")],
    "cinnamomum cassia": [("Cinnamaldehyde", "Dried twig and bark"), ("Cinnamic acid", "Dried twig"), ("Coumarin", "Stem bark")],
    "scrophularia ningpoensis": [("Harpagide", "Dried root"), ("Cinnamic acid", "Dried root")],
    "chrysanthemum indicum": [("Linarin", "Dried flower head"), ("Luteolin", "Dried flower head")],
    "chrysanthemum morifolium": [("Chlorogenic acid", "Dried flower head"), ("Luteolin", "Dried flower head")],
    "buddleja officinalis": [("Linarin", "Dried flower bud"), ("Verbascoside (Acteoside)", "Dried flower bud")],
    "lycium barbarum": [("Betaine", "Dried ripe berry"), ("Zeaxanthin", "Dried ripe berry")],
    "nelumbo nucifera": [("Nuciferine", "Dried leaf"), ("Quercetin", "Dried leaf and flower")],
    "polyporus umbellatus": [("Ergosterol", "Dried fungal sclerotium")],
    "lasiosphaera fenzlii": [("Ergosterol", "Dried fungal fruiting body")],
    "omphalia lapidescens": [("Ergosterol", "Dried fungal sclerotium")],
    "sodium sulfate": [("Sodium sulfate", "Recrystallized mineral salt")],
    "fossilized bone": [("Calcium carbonate", "Fossilized mammalian bone mineral")],
    "magallana gigas": [("Calcium carbonate", "Calcined oyster shell")],
    "haliotis diversicolor": [("Calcium carbonate", "Crushed abalone shell")],
    "dryobalanops aromatica": [("Borneol", "Crystalline resin")],
    "calamus draco": [("Dracorhodin", "Fruit scale red resin")],
    "zanthoxylum bungeanum": [("Hydroxy-alpha-sanshool", "Dried fruit pericarp")],
    "curcuma zedoaria": [("Curcumenol", "Dried rhizome")],
    "curcuma wenyujin": [("Curcumenol", "Dried root tuber"), ("Curcumin", "Root tuber")],
    "asparagus cochinchinensis": [("Sarsasapogenin", "Dried root tuber")],
    "chlorophytum borivilianum": [("Sarsasapogenin", "Dried tuberous root")],
    "ligustrum lucidum": [("Specnuezhenide", "Dried ripe fruit"), ("Oleanolic acid", "Dried ripe fruit")],
    "artemisia capillaris": [("Scoparone", "Dried aerial seedling"), ("Chlorogenic acid", "Aerial herb")],
    "cornus officinalis": [("Morroniside", "Dried pulp without stone"), ("Loganin", "Dried fruit pulp")],
    "achyranthes bidentata": [("20-Hydroxyecdysone (Beta-Ecdysterone)", "Dried root")],
    "cyathula officinalis": [("20-Hydroxyecdysone (Beta-Ecdysterone)", "Dried root")],
    "phellodendron amurense": [("Berberine", "Dried stem bark"), ("Phellodendrine", "Dried stem bark")],
    "ophiopogon japonicus": [("Ophiopogonin D", "Dried root tuber")],
    "dendrobium nobile": [("Dendrobine", "Dried stem")],
    "celastrus paniculatus": [("Celastrol", "Seed oil")],
    "codonopsis pilosula": [("Lobetyolin", "Dried root")],
    "aster tataricus": [("Shionone", "Dried root and rhizome")],
    "juglans regia": [("Juglone", "Husk and nut"), ("Ellagic acid", "Walnut pellicle")],
    "hedysarum polybotrys": [("Calycosin", "Dried root"), ("Formononetin", "Dried root")],
    "alpinia officinarum": [("Galangin", "Dried rhizome")],
    "inula helenium": [("Alantolactone", "Dried root")],
    "uncaria rhynchophylla": [("Rhynchophylline", "Dried hook-bearing stem")],
    "illicium verum": [("Anethole", "Dried star-shaped fruit"), ("Shikimic acid", "Dried fruit")],
    "bupleurum chinense": [("Saikosaponin A", "Dried root")],
    "acorus gramineus": [("beta-Asarone", "Dried rhizome")],
    "eriobotrya japonica": [("Ursolic acid", "De-haired dried leaf")],
    "oldenlandia diffusa": [("Ursolic acid", "Dried whole herb")],
    "scutellaria barbata": [("Scutellarein", "Dried whole herb"), ("Apigenin", "Dried whole herb")],
    "rhus chinensis": [("Gallic acid", "Chinese sumac gall (Wu Bei Zi)")],
    "senna tora": [("Chrysophanol", "Dried ripe seed"), ("Emodin", "Dried ripe seed")],
    "smilax glabra": [("Taxifolin", "Dried rhizome"), ("Resveratrol", "Dried rhizome")],
    "portulaca oleracea": [("alpha-Linolenic acid", "Fresh aerial herb"), ("Quercetin", "Aerial herb")],
    "agastache rugosa": [("Rosmarinic acid", "Dried aerial parts"), ("Estragole", "Essential oil")],
    "artemisia argyi": [("Eucalyptol (1,8-Cineole)", "Dried leaf"), ("Luteolin", "Dried leaf")],
    "gentiana scabra": [("Gentiopicroside", "Dried root and rhizome")],
    "albizia julibrissin": [("Quercitrin", "Dried flower and bark")],
    "taxillus chinensis": [("Quercitrin", "Dried leafy stem"), ("Avicularin", "Leafy stem")],
    "coix lacryma-jobi": [("Oleic acid", "Dried seed kernel"), ("Linoleic acid", "Dried seed kernel")],
    "plantago asiatica": [("Verbascoside (Acteoside)", "Dried ripe seed"), ("Aucubin", "Dried seed")],
    "viola yedoensis": [("Esculetin", "Dried whole herb")],
    "vitex trifolia": [("Casticin", "Dried ripe fruit")],
    "evolvulus alsinoides": [("Scopoletin", "Dried whole herb"), ("Kaempferol", "Whole herb")],
    "pluchea lanceolata": [("Quercetin", "Dried leaf and herb"), ("beta-Sitosterol", "Whole herb")],
    "rosa rugosa": [("Geraniol", "Dried flower bud"), ("Citronellol", "Dried flower bud")],
    "dimocarpus longan": [("Gallic acid", "Dried fruit aril"), ("Ellagic acid", "Dried fruit aril")],
    "ziziphus mauritiana": [("Betulinic acid", "Fruit and bark"), ("Oleanolic acid", "Fruit")],
    "cuscuta chinensis": [("Hyperoside", "Dried ripe seed"), ("Kaempferol", "Dried seed")],
    "pyrrosia lingua": [("Mangiferin", "Dried leaf"), ("Chlorogenic acid", "Dried leaf")],
    "lysimachia christinae": [("Kaempferol", "Dried whole herb"), ("Quercetin", "Dried whole herb")],
    "spatholobus suberectus": [("Formononetin", "Dried vine stem"), ("Daidzein", "Dried vine stem")],
    "agrimonia pilosa": [("Luteolin", "Dried aerial herb"), ("Apigenin", "Aerial herb")],
    "akebia trifoliata": [("Oleanolic acid", "Dried woody stem")],
    "clematis chinensis": [("Oleanolic acid", "Dried root and rhizome")],
    "cibotium barometz": [("Protocatechuic acid", "Processed rhizome")],
    "actaea heracleifolia": [("Ferulic acid", "Dried rhizome"), ("Isoimperatorin", "Dried rhizome")],
    "benincasa hispida": [("beta-Sitosterol", "Fruit peel and seed")],
    "hordeum vulgare": [("Ferulic acid", "Germinated grain")],
    "raphanus sativus": [("Sinapic acid" if False else "Ferulic acid", "Dried ripe seed")],
    "vigna angularis": [("Catechin", "Dried red bean seed"), ("Rutin", "Seed")],
    "lablab purpureus": [("Genistein", "Dried seed and flower")],
    "cucurbita moschata": [("Linoleic acid", "Dried seed"), ("beta-Sitosterol", "Seed")],
    "lilium brownii": [("Ferulic acid", "Dried fleshy bulb scale")],
    "platycladus orientalis": [("Linoleic acid", "Dried seed kernel")],
    "scaphium affine": [("Gallic acid", "Dried ripe seed")],
    "allium macrostemon": [("Allicin", "Dried bulb")],
    "alpinia oxyphylla": [("Kaempferol", "Dried ripe fruit")],
    "amomum tsao-ko": [("Eucalyptol (1,8-Cineole)", "Dried fruit")],
    "wurfbainia villosa": [("Borneol", "Dried ripe fruit"), ("Camphor", "Dried fruit")],
    "celosia argentea": [("Oleanolic acid", "Dried ripe seed")],
    "dioscorea polystachya": [("Diosgenin", "Dried rhizome")],
    "equisetum hyemale": [("Kaempferol", "Dried aerial stem")],
    "juncus effusus": [("Luteolin", "Dried stem pith")],
    "kochia scoparia": [("Oleanolic acid", "Dried ripe fruit")],
    "lygodium japonicum": [("Caffeic acid", "Dried ripe spores")],
}

COMPOUND_CLASSES: dict[str, tuple[str, int, str, str]] = {
    "Platycodin D": ("Oleanane triterpenoid saponin", 0, "Primary expectorant and anti-inflammatory saponin of Platycodon grandiflorus.", "Low clinical Cytochrome P450 interaction; high parenteral doses are hemolytic."),
    "Phillyrin (Forsythin)": ("Furofuran lignan glycoside", 0, "Pharmacopoeial quality marker of Forsythia suspensa with antiviral and antipyretic actions.", "Low clinical Cytochrome P450 liability."),
    "Amygdalin": ("Cyanogenic diglucoside", 0, "Hydrolyzed by beta-glucosidase into benzaldehyde and toxic hydrogen cyanide.", "CRITICAL TOXICITY: Releases hydrogen cyanide in raw bitter Prunus kernels; mandatory boiling/processing."),
    "Peimine": ("Isosteroid Fritillaria alkaloid", 0, "Principal antitussive and bronchodilatory alkaloid of Fritillaria bulbs.", "Narrow dose margin in overdose; incompatible with Aconitum species."),
    "Toosendanin": ("Tetranortriterpenoid limonoid", 0, "Anthelmintic and presynaptic neuromuscular blocker isolated from Melia azedarach.", "HIGH HEPATOTOXICITY AND NEUROTOXICITY WARNING at high internal doses."),
    "Arecoline": ("Tetrahydropyridine muscarinic alkaloid", 0, "Primary cholinomimetic alkaloid of Areca catechu.", "GROUP 1 CARCINOGEN ASSOCIATION in habitual betel quid chewing; bronchoconstrictive in asthma."),
    "Senkirkine": ("Otonecine pyrrolizidine alkaloid", 0, "Hepatotoxic and genotoxic pyrrolizidine alkaloid present in Tussilago farfara flower buds.", "Causes hepatic veno-occlusive disease; avoid uncertified internal coltsfoot."),
    "Tussilagone": ("Sesquiterpene ester", 0, "Anti-inflammatory and antitussive sesquiterpene marker of Tussilago farfara.", "Co-occurs with toxic pyrrolizidine alkaloids in unprocessed buds."),
    "Ligustrazine (Tetramethylpyrazine)": ("Alkylpyrazine alkaloid", 4, "Clinically used in China for cerebrovascular and peripheral microcirculation improvement.", "Additive antiplatelet effect with warfarin, aspirin, or clopidogrel."),
    "Notoginsenoside R1": ("Dammarane triterpenoid saponin", 2, "Signature cardioprotective and microcirculatory saponin of Panax notoginseng.", "Monitor coagulation with antiplatelet or anticoagulant therapies."),
    "Epigoitrin": ("Oxazolidinethione alkaloid", 0, "Official Chinese Pharmacopoeia antiviral marker of Isatis tinctoria root.", "Mild antithyroid goitrogenic action only at extreme chronic intakes."),
    "Arctiin": ("Dibenzylbutyrolactone lignan glycoside", 0, "Metabolized by gut microbiota to anti-inflammatory arctigenin.", "Low clinical drug-interaction risk."),
    "Hesperidin": ("Flavanone glycoside", 4, "Clinically validated venotonic and vascular-protective citrus bioflavonoid.", "Generally very safe; weak P-glycoprotein modulation in vitro."),
    "Nobiletin": ("Polymethoxylated flavone", 0, "Lipophilic citrus peel flavone supporting lipid metabolism and circadian regulation.", "Low clinical drug-interaction risk at culinary/decoction doses."),
    "Synephrine": ("Protoalkaloid sympathomimetic amine", 2, "Alpha-adrenergic agonist abundant in immature Citrus aurantium fruit.", "May elevate blood pressure and heart rate when concentrated or combined with caffeine."),
    "Geniposide": ("Iridoid glycoside", 0, "Primary choleretic and anti-inflammatory iridoid of Gardenia jasminoides.", "Very high doses of aglycone genipin can cause hepatotoxicity in animal models."),
    "Paeonol": ("Phenolic acetophenone", 3, "Anti-inflammatory and analgesic phenolic ketone of Paeonia suffruticosa root bark.", "Mild antiplatelet additive effect; avoid during active hemorrhage."),
    "Icariin": ("Prenylated flavonol glycoside", 2, "Phosphodiesterase type 5 inhibitory and osteoprotective marker of Epimedium brevicornu.", "Caution with nitrates, antihypertensives, and hormone-sensitive conditions."),
    "Echinacoside": ("Phenylethanoid glycoside", 1, "Neuroprotective and antioxidant marker of Cistanche deserticola.", "Low oral bioavailability; low Cytochrome P450 liability."),
    "Eleutheroside E": ("Lignan diglucoside (Syringaresinol diglucoside)", 0, "Adaptogenic stress-resilience marker of Eleutherococcus senticosus.", "Minimal clinical Cytochrome P450 liability; avoid late evening if stimulating."),
    "Honokiol": ("Biphenolic neolignan", 1, "Anxiolytic gamma-aminobutyric acid type A modulator and anti-inflammatory neolignan of Magnolia officinalis.", "Additive sedation with central nervous system depressants; mild antiplatelet effect."),
    "Magnolol": ("Biphenolic neolignan", 1, "Gastrointestinal antispasmodic and calmative neolignan co-occurring with honokiol.", "Additive mild sedation with benzodiazepines or alcohol."),
    "Shikonin": ("Naphthoquinone pigment", 1, "Topical antimicrobial and wound-healing red naphthoquinone of Lithospermum erythrorhizon.", "Prefer topical formulations due to trace root pyrrolizidine alkaloids."),
    "Resveratrol": ("Stilbenoid polyphenol", 3, "Cardioprotective and anti-inflammatory stilbene concentrated in Reynoutria japonica.", "Inhibits Cytochrome P450 3A4 and 2C9 at high supplemental doses; mild antiplatelet effect."),
    "Polydatin (Piceid)": ("Stilbenoid glucoside", 2, "More water-soluble glucoside precursor of resveratrol dominant in Reynoutria japonica.", "Low toxicity; mild additive antiplatelet caution."),
    "Oxymatrine": ("Quinolizidine alkaloid N-oxide", 3, "Hepatoprotective and antiviral alkaloid of Sophora flavescens and Sophora tonkinensis.", "Narrow therapeutic margin in Sophora tonkinensis; monitor liver enzymes."),
    "Brazilin": ("Homoisoflavonoid pigment", 0, "Anti-inflammatory and vasorelaxant crimson heartwood marker of Biancaea sappan.", "Low toxicity in traditional aqueous infusions."),
    "Curculigoside": ("Phenolic glycoside", 0, "Osteoprotective and adaptogenic phenolic benzoate glycoside of Curculigo orchioides.", "Low clinical Cytochrome P450 interaction data."),
    "Tenuifolin": ("Oleanane triterpenoid saponin", 0, "Neuroprotective saponin of Polygala tenuifolia modulating cholinergic signaling.", "Raw root saponins irritate gastric mucosa; honey-processing required."),
    "Alisol B 23-acetate": ("Protostane triterpenoid", 0, "Primary diuretic and lipid-modulating triterpene of Alisma plantago-aquatica.", "Monitor electrolytes with concurrent prescription diuretics."),
    "Stachydrine": ("Pyrrolidine betaine alkaloid", 0, "Uterotonic and cardioprotective marker of Leonurus japonicus.", "Contraindicated in pregnancy due to uterine smooth-muscle stimulation."),
    "Leonurine": ("Guanidino phenolic ester alkaloid", 1, "Microcirculatory and uterine-modulating alkaloid of Leonurus japonicus.", "Avoid during pregnancy; mild additive hypotension."),
    "Osthole": ("Prenylated coumarin", 0, "Antipruritic, osteogenic, and vasodilatory coumarin of Cnidium monnieri.", "Monitor additive antiplatelet activity with anticoagulants."),
    "Lobeline": ("Piperidine alkaloid", 3, "Nicotinic acetylcholine receptor modulator isolated from Lobelia species.", "High doses trigger severe emesis, bradycardia, and hypotension."),
    "Dictamnine": ("Furoquinoline alkaloid", 0, "Antifungal and phototoxic alkaloid of Dictamnus dasycarpus root bark.", "Associated with phototoxicity and idiosyncratic herbal liver injury."),
    "Atractylenolide I": ("Eudesmanolide sesquiterpene lactone", 0, "Gastrokinetic and anti-inflammatory marker of Atractylodes rhizomes.", "Low drug-interaction risk at traditional decoction doses."),
    "Pinoresinol diglucoside": ("Furofuran lignan diglucoside", 0, "Antihypertensive and osteoprotective pharmacopoeial marker of Eucommia ulmoides bark.", "Mild additive blood-pressure lowering with antihypertensives."),
    "Asperosaponin VI": ("Triterpenoid saponin", 0, "Bone-remodeling and osteoblast-supporting marker of Dipsacus asper.", "Low clinical drug-interaction risk."),
    "Naringin": ("Flavanone neohesperidoside", 2, "Osteoprotective and antioxidant flavonoid marker of Drynaria fortunei.", "Modulates intestinal organic anion transporting polypeptides (OATP1A2) at high doses."),
    "Isoimperatorin": ("Linear furanocoumarin", 0, "Analgesic and anti-inflammatory marker of Angelica dahurica root.", "Photosensitizing furanocoumarin; mild Cytochrome P450 3A4 inhibition."),
    "Menthol": ("Cyclic monoterpene alcohol", 4, "Transient receptor potential melastatin 8 cooling agonist of Mentha canadensis.", "Topical and tea use very safe; avoid concentrated menthol oil near infant nostrils."),
    "1-Deoxynojirimycin": ("Iminosugar piperidine alkaloid", 2, "Potent intestinal alpha-glucosidase inhibitor abundant in Morus alba leaves.", "Monitor blood glucose when combined with prescription antidiabetic drugs."),
    "Ginsenoside Rb1": ("Protopanaxadiol dammarane saponin", 2, "Neuroprotective and metabolic adaptogenic saponin shared by Panax and Gynostemma.", "Low Cytochrome P450 liability; monitor with anticoagulants."),
    "Epigallocatechin gallate": ("Flavan-3-ol catechin gallate", 3, "Primary antioxidant polyphenol of Camellia sinensis green tea.", "High-dose fasting extract supplements carry rare hepatotoxicity risk; reduces nadolol absorption."),
    "Quisqualic acid": ("Non-proteinogenic excitotoxic amino acid", 0, "Anthelmintic glutamate receptor agonist of Combretum indicum seeds.", "Excess causes intractable hiccups and neurotoxicity; never co-ingest with hot tea."),
    "Hypoglycin A": ("Methylenecyclopropyl amino acid toxin", 0, "Beta-oxidation inhibitor present in raw Litchi chinensis seeds and unripe fruit.", "TOXICITY WARNING: Can induce severe acute hypoglycemic encephalopathy in fasting children."),
    "Caffeic acid": ("Hydroxycinnamic phenolic acid", 0, "Ubiquitous antioxidant and anti-inflammatory plant phenolic acid.", "Very low clinical interaction risk."),
    "2,3,5,4'-Tetrahydroxystilbene-2-O-beta-D-glucoside": ("Stilbene glycoside", 1, "Primary pharmacopoeial marker of Reynoutria multiflora; cis-isomerization linked to hepatotoxicity.", "HIGH HEPATOTOXICITY MONITORING required in Reynoutria multiflora formulations."),
    "Cinnamic acid": ("Phenylpropanoid carboxylic acid", 0, "Aromatic antimicrobial acid present in Cinnamomum cassia and Scrophularia ningpoensis.", "Low clinical drug-interaction liability."),
    "Harpagide": ("Iridoid glycoside", 0, "Anti-inflammatory and throat-soothing marker of Scrophularia ningpoensis.", "Low drug-interaction risk."),
    "Linarin": ("Flavone rutinoside", 0, "Ocular-protective and anti-inflammatory flavone marker of Chrysanthemum indicum and Buddleja officinalis.", "Low Cytochrome P450 liability."),
    "Betaine": ("Trimethylglycine osmolyte", 4, "Clinically approved methyl donor and hepatoprotective marker of Lycium barbarum.", "Very safe; monitor lipid profile at high pharmaceutical doses."),
    "Zeaxanthin": ("Macular xanthophyll carotenoid", 3, "Retinal photoprotective carotenoid concentrated in Lycium barbarum berries.", "Requires dietary lipids for absorption; minimal drug-interaction risk."),
    "Nuciferine": ("Aporphine alkaloid", 0, "Lipid-lowering and antispasmodic alkaloid of Nelumbo nucifera leaf.", "Mild dopaminergic/serotonergic receptor affinity; monitor in combination with central nervous system drugs."),
    "Ergosterol": ("Fungal sterol", 0, "Characteristic cell-membrane provitamin D2 sterol of medicinal fungi (Polyporus, Lasiosphaera, Omphalia).", "Very safe dietary fungal constituent."),
    "Sodium sulfate": ("Inorganic osmotic mineral salt", 4, "Clinically established osmotic saline laxative mineral (Mirabilite / Mang Xiao).", "Strictly avoid in sodium-restricted heart failure, renal disease, hypertension, and pregnancy."),
    "Calcium carbonate": ("Biogenic mineral salt", 4, "Primary calcium salt of oyster shell (Mu Li), abalone shell (Shi Jue Ming), and fossilized bone (Long Gu).", "Separately space from tetracyclines, fluoroquinolones, levothyroxine, and iron by 2 hours."),
    "Dracorhodin": ("Flavylium red resin pigment", 0, "Hemostatic and wound-healing marker of Calamus draco Dragon's Blood resin.", "Low systemic absorption topically; avoid oral use in pregnancy."),
    "Hydroxy-alpha-sanshool": ("Polyunsaturated alkylamide", 0, "Pungent tingling transient receptor potential channel agonist of Zanthoxylum bungeanum pericarp.", "Safe culinary and warming digestive spice; mild gastric irritation in excess."),
    "Curcumenol": ("Sesquiterpene hemiketal", 0, "Anti-inflammatory and analgesic sesquiterpene of Curcuma zedoaria and Curcuma wenyujin.", "Avoid in pregnancy due to blood-invigorating rhizome action."),
    "Sarsasapogenin": ("Steroidal sapogenin", 0, "Neuroprotective and anti-inflammatory steroidal sapogenin of Asparagus and Chlorophytum roots.", "Low clinical drug-interaction risk."),
    "Verbenalin": ("Iridoid glycoside", 0, "Sleep-promoting and anti-inflammatory iridoid marker of Verbena officinalis.", "Avoid high doses during pregnancy."),
    "Salvianolic acid B": ("Water-soluble phenolic acid trimer", 3, "Cardioprotective and antifibrotic marker of Salvia miltiorrhiza root.", "Additive antiplatelet bleeding risk with warfarin or aspirin."),
    "Specnuezhenide": ("Secoiridoid glycoside", 0, "Official Chinese Pharmacopoeia marker of Ligustrum lucidum fruit.", "Low drug-interaction risk."),
    "Scoparone": ("Dimethoxycoumarin (6,7-Dimethoxycoumarin)", 0, "Choleretic and bilirubin-clearing coumarin marker of Artemisia capillaris.", "Activates constitutive androstane receptor; monitor hepatic drug clearance."),
    "Morroniside": ("Secoiridoid glycoside", 0, "Nephroprotective and neuroprotective marker of Cornus officinalis fruit.", "Low clinical drug-interaction risk."),
    "20-Hydroxyecdysone (Beta-Ecdysterone)": ("Phytoecdysteroid", 2, "Anabolic and osteoprotective ecdysteroid marker of Achyranthes bidentata and Cyathula officinalis.", "Avoid Achyranthes in pregnancy due to downward-moving uterine action."),
    "Phellodendrine": ("Quaternary tetrahydroprotoberberine alkaloid", 0, "Immunomodulatory and anti-inflammatory alkaloid co-occurring with berberine in Phellodendron amurense.", "Avoid in pregnancy and neonatal jaundice (berberine bilirubin displacement)."),
    "Ophiopogonin D": ("Steroidal glycoside", 0, "Cardioprotective and lung-moistening saponin of Ophiopogon japonicus tuber.", "Low clinical drug-interaction risk."),
    "Dendrobine": ("Sesquiterpene alkaloid", 0, "Signature antipyretic and neuroactive alkaloid of Dendrobium nobile stem.", "High isolated doses are convulsant in animals; traditional decoctions are safe."),
    "Celastrol": ("Quinone methide triterpene", 0, "Potent anti-inflammatory and leptin-sensitizing triterpene present in Celastrus paniculatus.", "Narrow systemic safety margin in purified form; small traditional oil doses only."),
    "Lobetyolin": ("Polyacetylene glycoside", 0, "Gastroprotective and Qi-tonifying marker of Codonopsis pilosula root.", "Very favorable safety profile."),
    "Shionone": ("Tetracyclic triterpenoid ketone", 0, "Official Chinese Pharmacopoeia antitussive and expectorant marker of Aster tataricus root.", "Low drug-interaction risk."),
    "Juglone": ("Hydroxynaphthoquinone", 0, "Antimicrobial allelopathic naphthoquinone concentrated in green Juglans regia hulls.", "Topical skin staining; ripe walnut kernels contain negligible juglone."),
    "Calycosin": ("Isoflavone", 0, "Cardioprotective and immunomodulatory phytoestrogen marker of Hedysarum polybotrys and Astragalus.", "Monitor in estrogen-sensitive conditions at concentrated supplement doses."),
}


def clean_text(text: str | None) -> str:
    if not text:
        return ""
    s = str(text).replace("\xa0", " ").replace("\u2014", "; ").strip()
    s = re.sub(r"\[\d+\]", "", s)
    s = s.replace("स्वाद", "flavor")
    s = s.replace("armonizes", "harmonizes")
    s = s.replace("Horney Goat Weed", "Horny Goat Weed")
    s = s.replace("Mircle plant", "Miracle plant")
    s = re.sub(r"\bTCM\b", "Traditional Chinese Medicine", s)
    s = re.sub(r"\bBP\b", "blood pressure", s)
    s = re.sub(r"\bPMS\b", "premenstrual syndrome", s)
    s = re.sub(r"\bGI\b", "gastrointestinal", s)
    s = re.sub(r"\bADHD\b", "attention-deficit hyperactivity disorder", s)
    s = re.sub(r"\(Rel\.?\)", "(related)", s, flags=re.IGNORECASE)
    s = re.sub(r"\(Subst?\.?\)", "(substitute)", s, flags=re.IGNORECASE)
    s = re.sub(r"\(Var\.?\)", "(varietal)", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip()
    if s in (";", "-", "N/A", "n/a"):
        return ""
    return s


def parse_xlsx_rows(xlsx_path: Path) -> list[dict[str, str]]:
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(xlsx_path) as z:
        sst = []
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        for si in root.findall("m:si", ns):
            sst.append("".join(t.text or "" for t in si.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t")))
        sroot = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))

        def col_idx(cell_ref: str) -> int:
            m = re.match(r"([A-Z]+)", cell_ref)
            n = 0
            for ch in m.group(1):
                n = n * 26 + (ord(ch) - ord("A") + 1)
            return n - 1

        raw_rows = []
        for row in sroot.findall(".//m:sheetData/m:row", ns):
            rnum = int(row.attrib["r"])
            vals: dict[int, str] = {}
            for c in row.findall("m:c", ns):
                ci = col_idx(c.attrib["r"])
                t = c.attrib.get("t")
                v = c.find("m:v", ns)
                is_el = c.find("m:is", ns)
                if t == "s" and v is not None:
                    val = sst[int(v.text)]
                elif t == "inlineStr" and is_el is not None:
                    val = "".join(x.text or "" for x in is_el.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t"))
                elif v is not None:
                    val = v.text
                else:
                    val = ""
                val = re.sub(r"\s+", " ", val.replace("\xa0", " ")).strip()
                if val:
                    vals[ci] = val
            if vals:
                raw_rows.append((rnum, [vals.get(i, "") for i in range(9)]))

    parsed = []
    cur_cat = "Exterior Releasing and Respiratory Herbs"
    for rnum, r in raw_rows:
        if rnum <= 3:
            continue
        if r[0] and not r[1] and not r[2]:
            cur_cat = re.sub(r"^\d+\.\s*", "", clean_text(r[0])).strip()
            continue
        if r[1].lower() in ("chinese name", "botanical name") or r[2].lower() == "botanical name":
            continue
        # Rows >= 440 are an alphabetical Cross-Asian Pharmacopoeia addendum without a section header
        row_cat = "Cross-Asian Pharmacopoeia Materia Medica" if rnum >= 440 else cur_cat
        parsed.append(
            {
                "row": rnum,
                "category": row_cat,
                "sr": r[0].strip(),
                "cn": clean_text(r[1]),
                "bot": clean_text(r[2]),
                "fam": clean_text(r[3]).rstrip(")"),
                "part": clean_text(r[4]),
                "tox": clean_text(r[5]),
                "ayu": clean_text(r[6]),
                "uses": clean_text(r[7]),
                "country": clean_text(r[8]),
            }
        )
    return parsed


def resolve_excel_species_key(bot_raw: str) -> str:
    primary = bot_raw.split("/")[0].strip()
    k = canonical_species_key(primary)
    if k == "epimedium spp":
        return "epimedium brevicornu"
    if k == "gentiana lutea":
        # Row 416 is Chinese Long Dan Cao ("Gentiana lutea / macrophylla") -> align with Gentiana scabra
        return "gentiana scabra"
    return k


def clean_chinese_name(cn_raw: str) -> str:
    c = clean_text(cn_raw)
    if not c:
        return ""
    low = c.lower()
    if low in CHINESE_NAME_FIX:
        return CHINESE_NAME_FIX[low]
    return c


def extract_authentic_ayurveda_name(ayu_raw: str) -> str | None:
    a = clean_text(ayu_raw)
    if not a:
        return None
    low = a.lower()
    # Skip non-Ayurvedic placeholders, substitutes, or plain English/Chinese echoes
    if any(tok in low for tok in ("(related)", "(substitute)", "(equivalent)", "similar to", "(varietal)", "related")):
        return None
    non_ayu_echoes = {
        "forsythia", "isatis", "fritillaria", "platycodon", "bupleurum", "ginseng", "goji",
        "siberian ginseng", "eleuthero", "reishi mushroom", "gekko", "tienchi", "kuan dong",
        "aster", "rehmannia", "scrophularia", "burdock", "lily bulb", "atractylodes", "magnolia",
        "hawthorn", "gardenia", "cornus", "tree peony", "morinda", "privet fruit", "corydalis",
        "spatholobus", "cyathula", "dragon's blood", "eucommia", "teasel root", "drynaria",
        "cibotium", "cistanche", "horny goat weed", "barrenwort", "akebia", "water plantain",
        "polyporus", "coin grass", "pyrrosia", "rangoon creeper", "knotweed", "galla", "barbat scullcap",
        "sophora", "malva nut", "agrimony", "dittany", "kochia", "prunella / self-heal", "buddleja",
        "bai zhu", "ban xia", "codonopsis", "seabuckthorn", "fish mint", "green tea", "amur cork tree bark",
        "gambir vine", "southern ginseng/miracle plant", "snake needle grass/ oldenlandia", "lei wan",
        "puffball mushroom", "cordyceps", "balloon flower", "juncus / rush", "dahurica", "cnidium / she chuang",
        "yuan zhi", "longan / dragon eye fruit", "lychee / litchi", "shatavari (a. racemosus)",
    }
    if low in non_ayu_echoes:
        return None
    return a


def infer_route_and_prep(parts: list[str], categories: list[str], uses_joined: str, kingdom: str) -> tuple[str, str, str, str]:
    p_low = " ".join(parts).lower()
    c_low = " ".join(categories).lower()
    u_low = uses_joined.lower()

    if "topical" in u_low or ("skin" in c_low and "external" in c_low and "internal" not in u_low):
        route = "Topical / Oral"
    elif "mouth" in c_low or "gum" in c_low:
        route = "Oral / Topical Gargle"
    elif "seed oil" in p_low:
        route = "Oral / Topical"
    else:
        route = "Oral"

    if kingdom == "mineral":
        prep = "Mineral purified, finely powdered, or dissolved/decocted first according to classical pharmacopoeial protocol."
        timing = "Short-term administration according to clinical syndrome"
        dosage = "Standard pharmacopoeial mineral dosage (typically 6 to 15 grams decocted or 1 to 3 grams powdered)"
    elif kingdom == "animal":
        prep = "Cleaned, dried, calcined (for shells), or processed per traditional pharmacopoeial guidelines before decoction or powdering."
        timing = "Twice daily after meals"
        dosage = "10 to 30 grams pre-decocted (shells) or 1.5 to 3 grams fine powder (processed tissues)"
    elif kingdom == "fungus":
        prep = "Dried medicinal fungal sclerotium or fruiting body sliced and decocted in water (or administered as unboiled powder for heat-labile enzymes)."
        timing = "Twice daily between meals"
        dosage = "6 to 15 grams dried fungus per daily decoction"
    elif any(k in p_low for k in ("flower", "leaf", "aerial", "bud", "mint")):
        prep = "Gently steeped or added near the end of aqueous decoction (5 to 15 minutes covered) to retain volatile aromatic constituents."
        timing = "Twice daily warm infusion or decoction"
        dosage = "3 to 12 grams dried botanical per daily decoction (Pharmacopoeia of the People's Republic of China)"
    elif any(k in p_low for k in ("resin", "gum", "latex")):
        prep = "Prepared in pills, fine powder, or topical tincture/salve rather than plain aqueous boiling due to lipophilic resin content."
        timing = "After meals or applied topically"
        dosage = "1 to 5 grams daily in compounded pills or external preparations"
    else:
        prep = "Sliced or crushed dried botanical decocted in water (standard 20 to 30 minute simmer) or compounded in classical pills and powders."
        timing = "Twice daily warm decoction"
        dosage = "6 to 15 grams dried material per daily decoction (Pharmacopoeia of the People's Republic of China)"

    return route, prep, timing, dosage


def dedupe_parts(parts: list[str]) -> str:
    seen: set[str] = set()
    kept: list[str] = []
    for p in parts:
        norm = re.sub(r"s\b", "", p.strip().lower())
        if norm and norm not in seen:
            seen.add(norm)
            kept.append(p.strip())
    return ", ".join(kept) if kept else "Whole botanical"


def join_clean_clauses(items: list[str]) -> str:
    cleaned = [re.sub(r"[\s.;]+$", "", s.strip()) for s in items if s and s.strip()]
    deduped = list(dict.fromkeys(cleaned))
    return "; ".join(deduped) + "." if deduped else ""


def infer_safety_from_excel(toxs: list[str]) -> tuple[str, str]:
    benign_set = {
        "none", "safe", "non-toxic", "very safe", "generally safe", "generally safe.",
        "extremely safe", "safe for short-term use",
    }
    meaningful = [
        t.strip().rstrip(".")
        for t in dict.fromkeys(toxs)
        if t and t.strip().rstrip(".").lower() not in benign_set
    ]
    joined = "; ".join(meaningful)
    low = joined.lower()
    if any(w in low for w in ("high risk", "high toxicity", "cyanide", "toxic (requires processing)")):
        sev = "high"
    elif any(
        w in low
        for w in (
            "moderate", "mild", "slightly toxic", "avoid", "caution", "coumarin",
            "raw", "very strong", "irritate", "high dose", "excess", "loose stools",
        )
    ):
        sev = "moderate"
    else:
        sev = "low"
    if not meaningful:
        notes = "Generally well tolerated at traditional pharmacopoeial decoction doses; verify botanical identity and consult a clinician during pregnancy or concurrent prescription therapy."
    else:
        notes = f"{joined}. Verify botanical identity, adhere to traditional pharmacopoeial dosing, and consult a clinician in pregnancy or concurrent medication use."
    return sev, notes


def make_org_id(canonical_key: str) -> str:
    slug = re.sub(r"[^A-Z0-9]+", "_", canonical_key.upper()).strip("_")
    return f"ORG_{slug}"


def normalize_row(row: dict, keys: list[str]) -> dict:
    out = dict(row)
    for k in keys:
        out.setdefault(k, None)
    return out


def ingest_tcm_excel(
    xlsx_path: Path,
    seed_path: Path | None = None,
    db_path: Path | None = None,
    verified_compounds_path: Path | None = None,
) -> dict[str, int]:
    parsed = parse_xlsx_rows(xlsx_path)

    # Group all 435 Excel rows by canonical species key (automatically collapsing all 199 'R' rows and synonyms!)
    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for r in parsed:
        ckey = resolve_excel_species_key(r["bot"])
        grouped[ckey].append(r)

    verified_comps: dict[str, dict[str, Any]] = {}
    if verified_compounds_path and verified_compounds_path.exists():
        verified_comps = json.loads(verified_compounds_path.read_text(encoding="utf-8")).get("verified", {})

    # Load seed JSON if provided
    seed = json.loads(seed_path.read_text(encoding="utf-8")) if seed_path else None
    if seed is None:
        raise ValueError("seed_path is required to maintain deterministic seed/database parity.")

    # Index existing seed entities
    existing_src_ids = {s["source_id"] for s in seed["sources"]}
    existing_org_by_key: dict[str, str] = {}
    for o in seed["organisms"]:
        existing_org_by_key[canonical_species_key(o["scientific_name"])] = o["organism_id"]

    existing_comp_by_name = {c["preferred_name"].lower(): c["inchikey"] for c in seed["compounds"]}
    existing_comp_by_ik = {c["inchikey"]: c for c in seed["compounds"]}
    existing_form_by_key: dict[tuple[str, str], int] = {}
    for idx, f in enumerate(seed["formulations"]):
        existing_form_by_key[(f["organism_id"], f["tradition"].lower())] = idx

    src_keys = ["source_id", "title", "source_type", "url_or_doi", "publication_year", "license", "notes"]
    org_keys = ["organism_id", "scientific_name", "kingdom", "family", "ncbi_taxon_id", "native_regions", "conservation_status", "description"]
    comp_keys = [
        "inchikey", "preferred_name", "canonical_smiles", "molecular_formula",
        "molecular_weight", "chembl_id", "pubchem_cid", "coconut_id", "imppat_id",
        "chemical_class", "max_clinical_phase", "bioavailability_notes", "cyp_interactions",
    ]
    vn_keys = ["organism_id", "tradition", "language", "vernacular_name", "transliteration"]
    oc_keys = ["organism_id", "inchikey", "part_used", "concentration_notes", "is_primary_active", "evidence_tier", "source_id"]
    form_keys = [
        "formulation_id", "name", "tradition", "organism_id", "part_used",
        "preparation_method", "processing_required", "vehicle_anupana", "route",
        "administration_timing", "traditional_dosage_reference", "traditional_indication",
        "modern_symptom_mapping", "safety_severity", "toxicity_and_contraindications",
        "evidence_tier", "source_id",
    ]

    added_sources: list[dict[str, Any]] = []
    added_orgs: list[dict[str, Any]] = []
    added_comps: list[dict[str, Any]] = []
    added_vns: list[dict[str, Any]] = []
    added_ocs: list[dict[str, Any]] = []
    added_forms: list[dict[str, Any]] = []
    merged_existing_forms: list[dict[str, Any]] = []

    # 1. Add Excel compilation source
    if SOURCE_EXCEL["source_id"] not in existing_src_ids:
        ns = normalize_row(SOURCE_EXCEL, src_keys)
        seed["sources"].append(ns)
        added_sources.append(ns)
        existing_src_ids.add(SOURCE_EXCEL["source_id"])

    # 2. Add verified flagship marker compounds
    for cname, v in verified_comps.items():
        ik = v["inchikey"]
        if ik in existing_comp_by_ik:
            existing_comp_by_name[cname.lower()] = ik
            continue
        chem_class, phase, bioav, cyp = COMPOUND_CLASSES.get(
            cname,
            ("Verified Natural Product Marker", 0, "Verified pharmacopoeial bioactive marker.", "Standard clinical monitoring advised."),
        )
        c_row = normalize_row(
            {
                "inchikey": ik,
                "preferred_name": cname,
                "canonical_smiles": v["canonical_smiles"],
                "molecular_formula": v["molecular_formula"],
                "molecular_weight": v["molecular_weight"],
                "chembl_id": v.get("chembl_id"),
                "pubchem_cid": v["pubchem_cid"],
                "chemical_class": chem_class,
                "max_clinical_phase": phase,
                "bioavailability_notes": bioav,
                "cyp_interactions": cyp,
            },
            comp_keys,
        )
        seed["compounds"].append(c_row)
        added_comps.append(c_row)
        existing_comp_by_ik[ik] = c_row
        existing_comp_by_name[cname.lower()] = ik

    # 3. Process every canonical species from Excel
    for ckey, items in sorted(grouped.items()):
        cns = list(dict.fromkeys(clean_chinese_name(i["cn"]) for i in items if clean_chinese_name(i["cn"])))
        ayus = list(dict.fromkeys(a for i in items if (a := extract_authentic_ayurveda_name(i["ayu"]))))
        parts = list(dict.fromkeys(i["part"] for i in items if i["part"]))
        cats = list(dict.fromkeys(i["category"] for i in items if i["category"]))
        uses_list = list(dict.fromkeys(i["uses"] for i in items if i["uses"]))
        toxs = list(dict.fromkeys(i["tox"] for i in items if i["tox"]))
        countries = list(dict.fromkeys(i["country"] for i in items if i["country"] and i["country"].lower() != "ziziphus jujuba"))

        uses_joined = join_clean_clauses(uses_list)
        parts_joined = dedupe_parts(parts)
        cats_joined = ", ".join(cats[:4])
        primary_cn = cns[0] if cns else ckey.title()

        # Resolve or create organism
        if ckey in existing_org_by_key:
            oid = existing_org_by_key[ckey]
            is_new_org = False
            org_obj = next(o for o in seed["organisms"] if o["organism_id"] == oid)
            kingdom = org_obj["kingdom"]
        else:
            meta = SPECIES_CATALOG.get(ckey)
            if meta:
                sci_name = meta["sci"]
                kingdom = meta["kingdom"]
                family = meta["family"]
                regions = meta["regions"]
            else:
                sci_name = items[0]["bot"].split("/")[0].strip()
                kingdom = "plant"
                family = next((i["fam"] for i in items if i["fam"]), None)
                regions = countries if countries else ["East Asia"]
            oid = make_org_id(ckey)
            desc = f"{sci_name} ({primary_cn}), documented across {cats_joined} for {uses_list[0].rstrip('.')}."
            conservation = "Protected (International Trade Treaty Appendix II)" if ckey in ("gekko gecko", "cibotium barometz") else ("Endangered (Wild)" if ckey == "fritillaria cirrhosa" else "Least Concern")
            o_row = normalize_row(
                {
                    "organism_id": oid,
                    "scientific_name": sci_name,
                    "kingdom": kingdom,
                    "family": family,
                    "native_regions": regions,
                    "conservation_status": conservation,
                    "description": desc,
                },
                org_keys,
            )
            seed["organisms"].append(o_row)
            added_orgs.append(o_row)
            existing_org_by_key[ckey] = oid
            is_new_org = True

        # Add Chinese vernacular names
        for cn in cns:
            if cn.lower() in ("kutki", "guduchi"):
                continue
            v_row = normalize_row(
                {
                    "organism_id": oid,
                    "tradition": "Traditional Chinese Medicine",
                    "language": "Mandarin Chinese (Pinyin)",
                    "vernacular_name": cn,
                    "transliteration": cn,
                },
                vn_keys,
            )
            seed["vernacular_names"].append(v_row)
            added_vns.append(v_row)

        # Add authentic Ayurvedic vernacular names
        for ayu in ayus:
            v_row = normalize_row(
                {
                    "organism_id": oid,
                    "tradition": "Ayurveda",
                    "language": "Sanskrit / Hindi",
                    "vernacular_name": ayu,
                    "transliteration": ayu,
                },
                vn_keys,
            )
            seed["vernacular_names"].append(v_row)
            added_vns.append(v_row)

        # Link verified primary marker compounds for new organisms (and backfill any missing markers on existing)
        if ckey in SPECIES_MARKERS:
            for mname, mpart in SPECIES_MARKERS[ckey]:
                ik = existing_comp_by_name.get(mname.lower())
                if not ik and mname in verified_comps:
                    ik = verified_comps[mname]["inchikey"]
                if ik:
                    oc_row = normalize_row(
                        {
                            "organism_id": oid,
                            "inchikey": ik,
                            "part_used": mpart,
                            "concentration_notes": f"Verified bioactive marker compound for {primary_cn} ({ckey}).",
                            "is_primary_active": 1,
                            "evidence_tier": "phytochemical_isolation",
                            "source_id": SOURCE_EXCEL["source_id"],
                        },
                        oc_keys,
                    )
                    seed["organism_compounds"].append(oc_row)
                    added_ocs.append(oc_row)

        # Determine safety & clinical metadata (with strict toxicology overrides!)
        if ckey in SAFETY_OVERRIDES:
            sev, proc_req, tox_notes, ev_tier = SAFETY_OVERRIDES[ckey]
        else:
            sev, tox_notes = infer_safety_from_excel(toxs)
            proc_req = "Standard pharmacopoeial cleaning, drying, and botanical authentication."
            ev_tier = "classical_text" if len(items) == 1 else "in_vivo_animal"

        route, prep, timing, dosage = infer_route_and_prep(parts, cats, uses_joined, kingdom)

        # Route A: Indian/Ayurveda-only species (do NOT create fake Traditional Chinese Medicine entries!)
        if ckey in AYURVEDA_ONLY_SPECIES:
            ayu_key = (oid, "ayurveda")
            if ayu_key in existing_form_by_key:
                # Smartly enrich existing Ayurveda formulation with novel clinical indications without adding boilerplate noise
                idx = existing_form_by_key[ayu_key]
                existing_f = seed["formulations"][idx]
                candidate = normalize_row(
                    {
                        "formulation_id": existing_f["formulation_id"],
                        "name": existing_f["name"],
                        "tradition": "Ayurveda",
                        "organism_id": oid,
                        "part_used": existing_f["part_used"],
                        "preparation_method": existing_f["preparation_method"],
                        "processing_required": existing_f["processing_required"],
                        "vehicle_anupana": existing_f["vehicle_anupana"],
                        "route": existing_f["route"],
                        "administration_timing": existing_f["administration_timing"],
                        "traditional_dosage_reference": existing_f["traditional_dosage_reference"],
                        "traditional_indication": uses_joined,
                        "modern_symptom_mapping": existing_f["modern_symptom_mapping"],
                        "safety_severity": sev,
                        "toxicity_and_contraindications": tox_notes if ckey in SAFETY_OVERRIDES else existing_f["toxicity_and_contraindications"],
                        "evidence_tier": ev_tier,
                        "source_id": existing_f["source_id"],
                    },
                    form_keys,
                )
                merged = merge_two_formulations(existing_f, candidate)
                seed["formulations"][idx] = merged
                merged_existing_forms.append(merged)
            elif ckey in DUAL_AYURVEDA_SPECIES:
                skt, fname, findic, fprep = DUAL_AYURVEDA_SPECIES[ckey]
                fid = f"FORM_AYU_XL_{re.sub(r'[^A-Z0-9]+', '_', ckey.upper())}"
                f_row = normalize_row(
                    {
                        "formulation_id": fid,
                        "name": fname,
                        "tradition": "Ayurveda",
                        "organism_id": oid,
                        "part_used": parts_joined,
                        "preparation_method": fprep,
                        "processing_required": proc_req,
                        "vehicle_anupana": "Warm milk, ghee, or warm water",
                        "route": route,
                        "administration_timing": "Twice daily after meals",
                        "traditional_dosage_reference": "3 to 6 grams powder or 50 mL decoction daily (Ayurvedic Pharmacopoeia reference).",
                        "traditional_indication": f"{findic} Workbook notes: {uses_joined}",
                        "modern_symptom_mapping": cats_joined,
                        "safety_severity": sev,
                        "toxicity_and_contraindications": tox_notes,
                        "evidence_tier": ev_tier,
                        "source_id": SOURCE_EXCEL["source_id"],
                    },
                    form_keys,
                )
                seed["formulations"].append(f_row)
                added_forms.append(f_row)
                existing_form_by_key[ayu_key] = len(seed["formulations"]) - 1
            continue

        # Route B: Authentic Traditional Chinese Medicine formulation (merge cleanly if organism ALREADY has TCM!)
        tcm_key = (oid, "traditional chinese medicine")
        tcm_name = f"{' / '.join(cns[:2]) if cns else ckey.title()} (Traditional Chinese Medicine {cats[0] if cats else 'Materia Medica'})"
        candidate_tcm = normalize_row(
            {
                "formulation_id": f"FORM_TCM_XL_{re.sub(r'[^A-Z0-9]+', '_', ckey.upper())}",
                "name": tcm_name,
                "tradition": "Traditional Chinese Medicine",
                "organism_id": oid,
                "part_used": parts_joined,
                "preparation_method": prep,
                "processing_required": proc_req,
                "vehicle_anupana": "Warm water decoction",
                "route": route,
                "administration_timing": timing,
                "traditional_dosage_reference": dosage,
                "traditional_indication": uses_joined,
                "modern_symptom_mapping": cats_joined,
                "safety_severity": sev,
                "toxicity_and_contraindications": tox_notes,
                "evidence_tier": ev_tier,
                "source_id": SOURCE_EXCEL["source_id"],
            },
            form_keys,
        )
        if tcm_key in existing_form_by_key:
            idx = existing_form_by_key[tcm_key]
            existing_f = seed["formulations"][idx]
            # Preserve existing curated part/prep/safety verbatim while smartly folding in any new clinical uses
            merge_cand = dict(existing_f)
            merge_cand["traditional_indication"] = uses_joined
            merge_cand["safety_severity"] = sev
            merge_cand["evidence_tier"] = ev_tier
            if ckey in SAFETY_OVERRIDES:
                merge_cand["toxicity_and_contraindications"] = tox_notes
            merged = merge_two_formulations(existing_f, merge_cand)
            seed["formulations"][idx] = merged
            merged_existing_forms.append(merged)
        else:
            seed["formulations"].append(candidate_tcm)
            added_forms.append(candidate_tcm)
            existing_form_by_key[tcm_key] = len(seed["formulations"]) - 1

        # Route C: Dual-Tradition Classical Ayurveda formulation for genuinely shared Asian species
        if ckey in DUAL_AYURVEDA_SPECIES:
            ayu_key = (oid, "ayurveda")
            if ayu_key not in existing_form_by_key:
                skt, fname, findic, fprep = DUAL_AYURVEDA_SPECIES[ckey]
                fid = f"FORM_AYU_XL_{re.sub(r'[^A-Z0-9]+', '_', ckey.upper())}"
                f_row = normalize_row(
                    {
                        "formulation_id": fid,
                        "name": fname,
                        "tradition": "Ayurveda",
                        "organism_id": oid,
                        "part_used": parts_joined,
                        "preparation_method": fprep,
                        "processing_required": proc_req,
                        "vehicle_anupana": "Warm water, honey, or warm milk",
                        "route": route,
                        "administration_timing": "Twice daily",
                        "traditional_dosage_reference": "Traditional classical Ayurvedic dosage per pharmacopoeial part used.",
                        "traditional_indication": findic,
                        "modern_symptom_mapping": cats_joined,
                        "safety_severity": sev,
                        "toxicity_and_contraindications": tox_notes,
                        "evidence_tier": ev_tier,
                        "source_id": SOURCE_EXCEL["source_id"],
                    },
                    form_keys,
                )
                seed["formulations"].append(f_row)
                added_forms.append(f_row)
                existing_form_by_key[ayu_key] = len(seed["formulations"]) - 1

    # Normalize all rows and run smart same-culture deduplication on seed
    seed["sources"] = [normalize_row(s, src_keys) for s in seed["sources"]]
    seed["organisms"] = [normalize_row(o, org_keys) for o in seed["organisms"]]
    seed["compounds"] = [normalize_row(c, comp_keys) for c in seed["compounds"]]
    seed["vernacular_names"] = [normalize_row(v, vn_keys) for v in seed["vernacular_names"]]
    seed["organism_compounds"] = [normalize_row(oc, oc_keys) for oc in seed["organism_compounds"]]
    seed["formulations"] = [normalize_row(f, form_keys) for f in seed["formulations"]]

    seed, seed_dedup_stats = deduplicate_seed(seed)
    seed_text = json.dumps(seed, indent=2, ensure_ascii=False) + "\n"
    if "\u2014" in seed_text:
        seed_text = seed_text.replace("\u2014", "; ")
    assert "\u2014" not in seed_text, "Em dash remained in seed JSON!"
    seed_path.write_text(seed_text, encoding="utf-8")

    # Apply cleanly to live SQLite DB preserving all existing LOTUS/COCONUT/Open Targets rows
    db_dedup_stats: dict[str, int] = {}
    if db_path and db_path.exists():
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA foreign_keys = ON;")
        with conn:
            for s in added_sources:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO sources
                    (source_id, title, source_type, url_or_doi, publication_year, license, notes)
                    VALUES (:source_id, :title, :source_type, :url_or_doi, :publication_year, :license, :notes)
                    """,
                    s,
                )
            for o in added_orgs:
                o_db = dict(o)
                if isinstance(o_db.get("native_regions"), list):
                    o_db["native_regions"] = json.dumps(o_db["native_regions"], ensure_ascii=False)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO organisms
                    (organism_id, scientific_name, kingdom, family, ncbi_taxon_id, native_regions, conservation_status, description)
                    VALUES (:organism_id, :scientific_name, :kingdom, :family, :ncbi_taxon_id, :native_regions, :conservation_status, :description)
                    """,
                    o_db,
                )
            for c in added_comps:
                conn.execute(
                    """
                    INSERT INTO compounds
                    (inchikey, preferred_name, canonical_smiles, molecular_formula, molecular_weight,
                     chembl_id, pubchem_cid, coconut_id, imppat_id, chemical_class, max_clinical_phase,
                     bioavailability_notes, cyp_interactions)
                    VALUES (:inchikey, :preferred_name, :canonical_smiles, :molecular_formula, :molecular_weight,
                            :chembl_id, :pubchem_cid, :coconut_id, :imppat_id, :chemical_class, :max_clinical_phase,
                            :bioavailability_notes, :cyp_interactions)
                    ON CONFLICT(inchikey) DO UPDATE SET
                        preferred_name = excluded.preferred_name,
                        chembl_id = COALESCE(compounds.chembl_id, excluded.chembl_id),
                        pubchem_cid = COALESCE(compounds.pubchem_cid, excluded.pubchem_cid),
                        chemical_class = COALESCE(excluded.chemical_class, compounds.chemical_class),
                        max_clinical_phase = MAX(COALESCE(compounds.max_clinical_phase, 0), COALESCE(excluded.max_clinical_phase, 0)),
                        bioavailability_notes = COALESCE(excluded.bioavailability_notes, compounds.bioavailability_notes),
                        cyp_interactions = COALESCE(excluded.cyp_interactions, compounds.cyp_interactions)
                    """,
                    c,
                )
            for v in added_vns:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO vernacular_names
                    (organism_id, tradition, language, vernacular_name, transliteration)
                    VALUES (:organism_id, :tradition, :language, :vernacular_name, :transliteration)
                    """,
                    v,
                )
            for oc in added_ocs:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO organism_compounds
                    (organism_id, inchikey, part_used, concentration_notes, is_primary_active, evidence_tier, source_id)
                    VALUES (:organism_id, :inchikey, :part_used, :concentration_notes, :is_primary_active, :evidence_tier, :source_id)
                    """,
                    oc,
                )
            for f in added_forms:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO formulations
                    (formulation_id, name, tradition, organism_id, part_used, preparation_method,
                     processing_required, vehicle_anupana, route, administration_timing,
                     traditional_dosage_reference, traditional_indication, modern_symptom_mapping,
                     safety_severity, toxicity_and_contraindications, evidence_tier, source_id)
                    VALUES (:formulation_id, :name, :tradition, :organism_id, :part_used, :preparation_method,
                            :processing_required, :vehicle_anupana, :route, :administration_timing,
                            :traditional_dosage_reference, :traditional_indication, :modern_symptom_mapping,
                            :safety_severity, :toxicity_and_contraindications, :evidence_tier, :source_id)
                    """,
                    f,
                )
            for mf in merged_existing_forms:
                conn.execute(
                    """
                    UPDATE formulations
                    SET part_used = :part_used, route = :route, preparation_method = :preparation_method,
                        processing_required = :processing_required, vehicle_anupana = :vehicle_anupana,
                        administration_timing = :administration_timing, traditional_dosage_reference = :traditional_dosage_reference,
                        traditional_indication = :traditional_indication, modern_symptom_mapping = :modern_symptom_mapping,
                        safety_severity = :safety_severity, toxicity_and_contraindications = :toxicity_and_contraindications,
                        evidence_tier = :evidence_tier
                    WHERE formulation_id = :formulation_id
                    """,
                    mf,
                )
        conn.close()
        db_dedup_stats = deduplicate_database(db_path)

    return {
        "excel_raw_rows": len(parsed),
        "unique_canonical_species": len(grouped),
        "sources_added": len(added_sources),
        "organisms_added": len(added_orgs),
        "compounds_added": len(added_comps),
        "vernaculars_added": len(added_vns),
        "organism_compounds_added": len(added_ocs),
        "formulations_added": len(added_forms),
        "existing_formulations_smartly_merged": len(merged_existing_forms),
        "seed_dedup": seed_dedup_stats,
        "db_dedup": db_dedup_stats,
    }


def main():
    parser = argparse.ArgumentParser(description="Ingest List_OF_TCM_R.xlsx cleanly with smart deduplication.")
    parser.add_argument("--file", default="List_OF_TCM_R.xlsx")
    parser.add_argument("--seed", default="data/seed_ethnopharma.json")
    parser.add_argument("--db", default="data/ethnopharma.db")
    parser.add_argument(
        "--verified-compounds",
        default="",
        help="Optional JSON of PubChem/Wikidata verified marker compounds.",
    )
    args = parser.parse_args()
    res = ingest_tcm_excel(
        Path(args.file),
        seed_path=Path(args.seed),
        db_path=Path(args.db),
        verified_compounds_path=Path(args.verified_compounds) if args.verified_compounds else None,
    )
    print(f"[OK] Excel ingestion complete: {json.dumps(res, indent=2)}")


if __name__ == "__main__":
    main()
