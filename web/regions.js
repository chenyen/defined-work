const province = document.querySelector("#province");
const city = document.querySelector("#city");
const county = document.querySelector("#county");

function setOptions(select, placeholder, names) {
  select.replaceChildren(new Option(placeholder, ""));
  for (const name of names) {
    select.add(new Option(name, name));
  }
  select.disabled = names.length === 0;
}

async function loadRegions() {
  const response = await fetch("/regions.json");
  if (!response.ok) throw new Error("Unable to load regions");
  const regions = await response.json();
  setOptions(province, "省份", Object.keys(regions));

  province.addEventListener("change", () => {
    setOptions(city, "城市", Object.keys(regions[province.value] ?? {}));
    setOptions(county, "区县", []);
  });
  city.addEventListener("change", () => {
    setOptions(county, "区县", regions[province.value]?.[city.value] ?? []);
  });
}

loadRegions().catch(() => {
  const message = document.querySelector("#region-error");
  message.textContent = "区域数据加载失败，请刷新页面。";
  message.hidden = false;
});
