require "yaml"

repository, app = ARGV.map { |file| YAML.safe_load_file(file) }
abort "Invalid HAsset repository identity" unless repository == {
  "name" => "HAsset",
  "url" => "https://github.com/83degrees/HAsset"
}

required = {
  "name" => "HAsset", "slug" => "hasset", "arch" => ["amd64", "aarch64"],
  "startup" => "application", "boot" => "auto", "init" => true, "timeout" => 45,
  "ingress" => true, "ingress_port" => 8099, "panel_admin" => true,
  "panel_title" => "HAsset", "panel_icon" => "mdi:devices", "backup" => "cold",
  "homeassistant_api" => true, "homeassistant" => "2026.11.0",
  "options" => {}, "schema" => {}
}
required.each do |key, value|
  abort "Unexpected HAsset App config value for #{key}" unless app[key] == value
end

allowed = required.keys + ["description", "version"]
abort "App config includes an unreviewed key" unless (app.keys - allowed).empty?
abort "App description must be present" if app.fetch("description", "").strip.empty?
unless app.fetch("version", "").match?(/\A\d+\.\d+\.\d+(?:-beta\.[1-9]\d*)?\z/)
  abort "App version is not a supported stable or Beta version"
end

puts "HAsset repository and App manifests passed"
