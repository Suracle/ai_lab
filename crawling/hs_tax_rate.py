import requests
import pandas as pd
import json
import time
import os
import sys

BASE = "https://hts.usitc.gov/reststop/exportList"
OUT_DIR = "data"
os.makedirs(OUT_DIR, exist_ok=True)

def fetch_hts_range(start, end, fmt="JSON", styles="true", retries=3):
    """HTS 범위 데이터를 가져오는 함수"""
    params = {"from": start, "to": end, "format": fmt, "styles": styles}
    
    for attempt in range(1, retries + 1):
        try:
            print(f"  -> 시도 {attempt}: {start}-{end}")
            resp = requests.get(BASE, params=params, timeout=30)
            
            if resp.status_code == 200:
                ct = resp.headers.get("Content-Type", "")
                if "application/json" in ct or fmt.upper() == "JSON":
                    return resp.json()
                else:
                    return resp.text
                    
            elif resp.status_code in (500, 502, 503, 504):
                print(f"  -> 서버 에러 {resp.status_code}, 재시도 중... ({attempt}/{retries})")
                time.sleep(2 * attempt)
                continue
            else:
                print(f"  -> 클라이언트 에러 {resp.status_code}")
                resp.raise_for_status()
                
        except requests.RequestException as e:
            print(f"  -> 요청 에러 (시도 {attempt}): {e}")
            if attempt < retries:
                time.sleep(2 * attempt)
                continue
            else:
                raise RuntimeError(f"Failed to fetch {start}-{end} after {retries} attempts: {e}")
    
    raise RuntimeError(f"Failed to fetch {start}-{end} after {retries} attempts")

def find_articles_in_response(response_data):
    """API 응답에서 실제 관세 데이터 배열을 찾는 함수"""
    if isinstance(response_data, list):
        return response_data
    
    if isinstance(response_data, dict):
        # 다양한 키 이름으로 시도
        possible_keys = [
            "results", "articles", "tariff", "data", "items", 
            "tariffItems", "htsItems", "schedule", "entries"
        ]
        
        for key in possible_keys:
            if key in response_data and isinstance(response_data[key], list):
                return response_data[key]
        
        # 첫 번째 리스트 값을 찾기
        for key, value in response_data.items():
            if isinstance(value, list) and len(value) > 0:
                return value
    
    return []

def extract_all_fields(article):
    """실제 USITC API 응답 구조에 맞춰 필드 추출"""
    
    # 기본 필드 추출
    hts_number = article.get('htsno', '')
    stat_suffix = article.get('statisticalSuffix', '')
    description = article.get('description', '')
    units = article.get('units', [])
    general_rate = article.get('general', '')
    special_rate = article.get('special', '')
    other_rate = article.get('other', '')
    indent_level = article.get('indent', '0')
    
    # 수량단위 처리 (리스트를 문자열로)
    if isinstance(units, list):
        unit_str = ', '.join(units) if units else ''
    else:
        unit_str = str(units) if units else ''
    
    # indent 레벨로 항목 타입 구분
    # indent 0 = 주요 헤딩, indent 1+ = 서브헤딩/항목
    is_main_heading = (indent_level == '0' or indent_level == 0)
    
    # 한국 관련 특별 관세율 추출
    korea_rate = None
    if special_rate and 'KR' in special_rate.upper():
        korea_rate = extract_korea_tariff_rate(special_rate)
    
    # 한국에 적용되는 최종 관세율 결정 로직
    if is_main_heading:
        # 헤딩은 관세율이 없음
        final_rate = "N/A (헤딩)"
        final_rate_numeric = 0.0
    else:
        # 실제 관세 항목의 경우
        if korea_rate:
            # KORUS FTA 혜택이 있는 경우 - 한국 특별 관세율 적용
            final_rate = korea_rate
            final_rate_numeric = parse_tariff_to_number(korea_rate)
        elif general_rate:
            # KORUS FTA 혜택이 없는 경우 - 일반 관세율 적용
            final_rate = general_rate
            final_rate_numeric = parse_tariff_to_number(general_rate)
        else:
            # 관세율 정보가 없는 경우 - 0%로 처리 (대부분 무관세)
            final_rate = "0%"
            final_rate_numeric = 0.0
    
    # 관세율 정리 (빈 문자열 처리)
    def clean_rate(rate):
        if rate is None or rate == '':
            return 'N/A' if is_main_heading else '0%'
        return str(rate).strip()
    
    return {
        'hts_number': hts_number,
        'stat_suffix': stat_suffix,
        'description': description,
        'unit_of_quantity': unit_str,
        'general_rate': clean_rate(general_rate),
        'special_rate_raw': special_rate or '',
        'korea_specific_rate': korea_rate or ('N/A' if is_main_heading else ''),
        'column2_rate': clean_rate(other_rate),
        'final_rate_for_korea': final_rate_numeric,  # 숫자로 반환 (계산용)
        'final_rate_display': final_rate,  # 문자열 (표시용)
        'chapter': hts_number[:2] if hts_number else '',
        'indent_level': str(indent_level),
        'item_type': '헤딩' if is_main_heading else '관세항목',
        
        # 추가 유용한 정보
        'has_korea_benefit': bool(korea_rate and korea_rate != general_rate),
        'tariff_savings': calculate_savings(general_rate, korea_rate) if korea_rate and general_rate else '',
        
        # 계산용 숫자 필드들
        'general_rate_numeric': parse_tariff_to_number(general_rate),
        'korea_rate_numeric': parse_tariff_to_number(korea_rate) if korea_rate else 0.0,
    }

def find_korea_rate(special_data):
    """특별 관세율 데이터에서 한국 관련 정보를 찾는 함수"""
    korea_text = None
    
    if isinstance(special_data, dict):
        for key, value in special_data.items():
            if 'KR' in str(key).upper() or 'KOREA' in str(key).upper():
                korea_text = str(value)
                break
        if not korea_text:
            for value in special_data.values():
                if isinstance(value, str) and ('KR' in value.upper() or 'KOREA' in value.upper()):
                    korea_text = value
                    break
    elif isinstance(special_data, list):
        for item in special_data:
            if isinstance(item, str) and ('KR' in item.upper() or 'KOREA' in item.upper()):
                korea_text = item
                break
    elif isinstance(special_data, str):
        if 'KR' in special_data.upper() or 'KOREA' in special_data.upper():
            korea_text = special_data
    
    # 한국 관련 텍스트에서 실제 관세율만 추출
    if korea_text:
        return extract_korea_tariff_rate(korea_text)
    
    return None

def parse_tariff_to_number(rate_str):
    """관세율 문자열을 숫자로 변환"""
    if not rate_str or rate_str in ['N/A', 'N/A (헤딩)', '데이터 없음', '']:
        return 0.0
    
    rate_str = str(rate_str).strip()
    
    # "Free" 또는 "무관세" 처리
    if rate_str.upper() in ['FREE', '무관세']:
        return 0.0
    
    # 퍼센트 처리 (예: "3.9%" -> 3.9)
    if '%' in rate_str and '¢' not in rate_str:
        try:
            return float(rate_str.replace('%', '').strip())
        except:
            pass
    
    # 복잡한 관세율 (예: "1.7¢/kg on lead content")의 경우 0으로 처리
    # 실제 계산에는 별도 로직이 필요하므로
    if any(unit in rate_str.lower() for unit in ['¢', 'kg', 'content', '/', 'on']):
        return 0.0
    
    # 숫자만 있는 경우
    try:
        return float(rate_str)
    except:
        return 0.0

def calculate_savings(general_rate, korea_rate):
    """KORUS FTA로 절약되는 관세율 계산"""
    if not general_rate or not korea_rate:
        return ''
    
    try:
        # "Free" 처리
        if korea_rate.upper() in ['FREE', '무관세']:
            korea_pct = 0
        else:
            korea_pct = float(korea_rate.replace('%', ''))
        
        if general_rate.upper() in ['FREE', '무관세']:
            general_pct = 0
        else:
            general_pct = float(general_rate.replace('%', ''))
        
        savings = general_pct - korea_pct
        return f"{savings:.1f}%p" if savings > 0 else "0%p"
        
    except:
        return 'N/A'

def extract_korea_tariff_rate(korea_text):
    """한국 관련 텍스트에서 실제 관세율 추출"""
    import re
    
    # 패턴들:
    # "Free (A,AU,BH,CL,CO,D,E,IL,JO,KR,MA,OM,P,PA,PE,S,SG)" -> "Free"
    # "2.4% (A,AU,BH,CL,CO,D,E,IL,JO,KR,MA,OM,P,PA,PE,S,SG)" -> "2.4%"
    # "Free" -> "Free"
    # "무관세" -> "무관세"
    
    # KR이 포함된 경우에만 처리
    if 'KR' not in korea_text.upper():
        return None
    
    # 괄호 앞의 관세율 부분 추출
    pattern = r'^([^(]+)'
    match = re.match(pattern, korea_text.strip())
    
    if match:
        rate = match.group(1).strip()
        # 빈 문자열이 아닌 경우만 반환
        if rate:
            return rate
    
    # 패턴 매칭이 안 되면 전체 텍스트에서 관세율 키워드 찾기
    if any(keyword in korea_text.upper() for keyword in ['FREE', '무관세', 'DUTY FREE']):
        return "Free"
    
    # 퍼센트가 있으면 숫자+% 추출
    percent_pattern = r'(\d+(?:\.\d+)?%)'
    percent_match = re.search(percent_pattern, korea_text)
    if percent_match:
        return percent_match.group(1)
    
    return None

def main():
    print("🚀 미국 HTS 관세율 전체 크롤링 시작")
    print("="*60)
    
    all_rows = []
    failed_chapters = []
    
    # 전체 챕터 크롤링 (01-99)
    for chapter in range(1, 100):
        start = f"{chapter:02d}00"
        end = f"{chapter:02d}99"
        
        print(f"📦 챕터 {chapter:02d} ({start}-{end}) 크롤링 중...")
        
        try:
            data = fetch_hts_range(start, end, fmt="JSON", styles="true", retries=3)
            articles = find_articles_in_response(data)
            
            if not articles:
                print(f"  ⚠️  데이터 없음")
                continue
            
            chapter_count = 0
            for article in articles:
                try:
                    extracted = extract_all_fields(article)
                    if extracted['hts_number']:  # HTS 번호가 있는 경우만 추가
                        all_rows.append(extracted)
                        chapter_count += 1
                except Exception as e:
                    print(f"    ❌ 개별 항목 처리 실패: {e}")
                    continue
            
            print(f"  ✅ {chapter_count}개 항목 추가 (총 {len(all_rows):,}개)")
            
            # 중간 저장 (20챕터마다)
            if chapter % 20 == 0:
                interim_path = os.path.join(OUT_DIR, f"hts_interim_{chapter:02d}.csv")
                pd.DataFrame(all_rows).to_csv(interim_path, index=False, encoding="utf-8")
                print(f"  💾 중간 저장: {interim_path}")
            
        except Exception as e:
            print(f"  ❌ 챕터 {chapter} 실패: {e}")
            failed_chapters.append(chapter)
        
        # 서버 부하 방지
        time.sleep(0.5)
    
    # 최종 저장
    if all_rows:
        print(f"\n💾 최종 저장 중... (총 {len(all_rows):,}개 항목)")
        
        df = pd.DataFrame(all_rows)
        
        # JSON 저장
        json_path = os.path.join(OUT_DIR, "hts_complete_data.json")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(all_rows, f, ensure_ascii=False, indent=2)
        
        # CSV 저장
        csv_path = os.path.join(OUT_DIR, "hts_complete_data.csv") 
        df.to_csv(csv_path, index=False, encoding="utf-8")
        
        # Excel 저장 (용량이 클 수 있으니 선택적으로)
        if len(all_rows) < 100000:  # 10만개 미만일 때만
            try:
                excel_path = os.path.join(OUT_DIR, "hts_complete_data.xlsx")
                df.to_excel(excel_path, index=False, engine="openpyxl")
                print(f"✅ Excel 파일: {excel_path}")
            except Exception as e:
                print(f"⚠️  Excel 저장 실패 (용량 문제): {e}")
        
        print(f"✅ JSON 파일: {json_path}")
        print(f"✅ CSV 파일: {csv_path}")
        
        # 통계 출력
        print(f"\n📊 최종 통계:")
        print(f"  총 항목 수: {len(all_rows):,}")
        print(f"  실패한 챕터: {failed_chapters if failed_chapters else '없음'}")
        
        # 컬럼별 데이터 완성도
        print(f"\n📊 데이터 완성도:")
        for col in ['hts_number', 'description', 'general_rate', 'korea_specific_rate', 'final_rate_for_korea']:
            non_empty = (df[col] != "").sum()
            non_na = (~df[col].isin(["", "N/A", "N/A (헤딩)", "데이터 없음"])).sum()
            total = len(df)
            print(f"  {col}: {non_empty:,}/{total:,} ({non_empty/total*100:.1f}%) | 유효데이터: {non_na:,} ({non_na/total*100:.1f}%)")
        
        # 챕터별 분포
        chapter_counts = df['chapter'].value_counts().sort_index()
        print(f"\n📊 챕터별 항목 수 (상위 10개):")
        for chapter, count in chapter_counts.head(10).items():
            print(f"  Chapter {chapter}: {count:,}개")
        
        # 한국 혜택 통계
        korea_benefits = df['has_korea_benefit'].sum()
        print(f"\n🇰🇷 한국 관세 혜택:")
        print(f"  KORUS FTA 혜택 항목: {korea_benefits:,}개 ({korea_benefits/len(df)*100:.1f}%)")
        
        # 관세율 분포
        print(f"\n💰 관세율 분포 (상위 10개):")
        rate_counts = df['final_rate_for_korea'].value_counts().head(10)
        for rate, count in rate_counts.items():
            print(f"  '{rate}': {count:,}개")
    
    else:
        print("\n❌ 수집된 데이터가 없습니다.")
    
    print("\n🎉 크롤링 완료!")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n⚠️ 사용자에 의해 크롤링이 중단되었습니다.")
        sys.exit(1)
    except Exception as e:
        print(f"\n❌ 예상치 못한 오류 발생: {e}")
        sys.exit(1)