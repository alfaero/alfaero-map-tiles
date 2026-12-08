// Patch cirurgico da REA no Remote Config `map_downloads` + tabela `online_maps` (spec 012).
// Roda no container do backoffice: `php artisan tinker --no-interaction < rc_rea.php`.
// Entrada: /tmp/rea_rc_req.json {"file_name": "...", "url": "...", "dry_run": bool}
// Saida: uma linha "REA_RC_RESULT {json}". Sobe map_version em 1, troca file_name e URL online; nenhum
// outro item muda (conferido relendo o Remote Config). Copia do valor anterior em /tmp/rea_rc_backup_<ts>.json.
$id = "9fd58876-dfa6-4e8b-927a-98155cb31258";
$req = json_decode(file_get_contents("/tmp/rea_rc_req.json"), true);
$s = app(\App\Services\FirebaseRemoteConfigService::class);
$raw = $s->getRawParameterValue("map_downloads");
$result = ["ok" => false];
$data = json_decode((string) $raw, true);
if (!is_array($data)) { echo "REA_RC_RESULT " . json_encode(["ok" => false, "error" => "map_downloads ilegivel"]) . "\n"; return; }
$ts = gmdate("Ymd\THis\Z");
file_put_contents("/tmp/rea_rc_backup_$ts.json", $raw);
$n = 0; $oldVersion = null; $newVersion = null;
foreach ($data as &$region) {
  foreach ($region["items"] as &$it) {
    if (($it["id"] ?? null) === $id) {
      $oldVersion = (int) $it["map_version"];
      $newVersion = $oldVersion + 1;
      $it["map_version"] = $newVersion;
      $it["file_name"] = $req["file_name"];
      $it["map_online_url"] = $req["url"];
      $it["extension_remote"] = "webp";
      $n++;
    }
  }
}
unset($region, $it);
if ($n !== 1) { echo "REA_RC_RESULT " . json_encode(["ok" => false, "error" => "REA encontrada $n vezes"]) . "\n"; return; }
if (!empty($req["dry_run"])) {
  echo "REA_RC_RESULT " . json_encode(["ok" => true, "dry_run" => true, "from" => $oldVersion, "to" => $newVersion]) . "\n"; return;
}
$ok = $s->setRemoteConfigValue("map_downloads", json_encode($data, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE));
$back = json_decode((string) $s->getRawParameterValue("map_downloads"), true);
$old = json_decode($raw, true);
$other = 0; $rea = null;
foreach ($back as $i => $r) {
  foreach ($r["items"] as $j => $it) {
    if (($it["id"] ?? null) === $id) { $rea = $it; continue; }
    if (($old[$i]["items"][$j] ?? null) != $it) { $other++; }
  }
}
DB::table("online_maps")->where("uuid", $id)->update([
  "file_name" => $req["file_name"], "map_version" => $newVersion, "tileserver_format" => "webp", "updated_at" => now(),
]);
echo "REA_RC_RESULT " . json_encode([
  "ok" => $ok && $other === 0 && $rea && $rea["map_version"] === $newVersion && $rea["file_name"] === $req["file_name"],
  "from" => $oldVersion, "to" => $newVersion, "other_changed" => $other, "backup" => "/tmp/rea_rc_backup_$ts.json",
], JSON_UNESCAPED_SLASHES) . "\n";
