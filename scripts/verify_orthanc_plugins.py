import json
import urllib.request
import urllib.error
import sys

def check_url(url):
    try:
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req) as response:
            return json.loads(response.read().decode('utf-8'))
    except urllib.error.URLError as e:
        print(f"Error connecting to {url}: {e}", file=sys.stderr)
        return None
    except json.JSONDecodeError as e:
        print(f"Error parsing JSON from {url}: {e}", file=sys.stderr)
        return None

def main():
    base_url = "http://localhost:8042"
    report = {}

    print("Checking Orthanc system info...")
    system_info = check_url(f"{base_url}/system")
    if system_info is None:
        print("Orthanc is not running or accessible on http://localhost:8042", file=sys.stderr)
        sys.exit(1)
    
    report["system"] = system_info
    print(f"Orthanc Version: {system_info.get('Version')}")
    print(f"Orthanc Name: {system_info.get('Name')}")
    print(f"DICOM Port: {system_info.get('DicomPort')}")

    print("\nChecking Orthanc plugins...")
    plugins = check_url(f"{base_url}/plugins")
    report["plugins"] = plugins
    if plugins:
        print(f"Loaded Plugins: {', '.join(plugins)}")
        if "pixels-masker" in plugins:
            print("SUCCESS: pixels-masker plugin is loaded!")
            report["pixels_masker_loaded"] = True
        else:
            print("WARNING: pixels-masker plugin is NOT loaded!", file=sys.stderr)
            report["pixels_masker_loaded"] = False
    else:
        print("No plugins loaded or failed to query plugins.", file=sys.stderr)
        report["pixels_masker_loaded"] = False

    print("\nChecking Orthanc studies...")
    studies = check_url(f"{base_url}/studies")
    report["studies"] = studies
    if studies is not None:
        print(f"Number of studies in Orthanc: {len(studies)}")
    else:
        print("Failed to query studies.", file=sys.stderr)

    # Save report
    report_path = "orthanc_system_report.json"
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=4)
    print(f"\nReport written to {report_path}")

if __name__ == "__main__":
    main()
