import {
  mdiAirConditioner, mdiBattery, mdiDesktopTowerMonitor, mdiDishwasher, mdiElectricSwitch,
  mdiElectricSwitchClosed, mdiEvStation, mdiFan, mdiFlash, mdiFridge, mdiFridgeOutline,
  mdiFridgeTop, mdiFuse, mdiHairDryer, mdiLightbulb, mdiMeterElectric, mdiMicrowave, mdiNas,
  mdiPowerPlug, mdiShieldCheck, mdiSolarPanel, mdiSolarPowerVariant, mdiSourceBranch, mdiStove,
  mdiTelevision, mdiTransmissionTower, mdiTumbleDryer, mdiWashingMachine, mdiWaterBoiler,
  mdiWaterCheck, mdiWifi, mdiZigbee,
} from "@mdi/js";
import en from "../translations/en.json";
import es from "../translations/es.json";

export const TYPES = {
  grid: ["gridCategory", mdiTransmissionTower],
  solar_panels: ["gridCategory", mdiSolarPanel],
  inverter: ["gridCategory", mdiSolarPowerVariant],
  battery: ["gridCategory", mdiBattery],
  ev_charger: ["gridCategory", mdiEvStation],
  main_switch: ["protectionCategory", mdiElectricSwitch],
  surge_protector: ["protectionCategory", mdiShieldCheck],
  rcd: ["protectionCategory", mdiFuse],
  breaker: ["protectionCategory", mdiElectricSwitchClosed],
  subpanel: ["distributionCategory", mdiElectricSwitch],
  junction: ["distributionCategory", mdiSourceBranch],
  smart_plug: ["metersCategory", mdiPowerPlug],
  inline_meter: ["metersCategory", mdiMeterElectric],
  meter_generic: ["metersCategory", mdiMeterElectric],
  meter_zigbee: ["metersCategory", mdiZigbee, false],
  meter_wifi: ["metersCategory", mdiWifi, false],
  hair_dryer: ["appliancesCategory", mdiHairDryer],
  air_conditioner: ["appliancesCategory", mdiAirConditioner],
  washing_machine: ["appliancesCategory", mdiWashingMachine],
  dryer: ["appliancesCategory", mdiTumbleDryer],
  dishwasher: ["appliancesCategory", mdiDishwasher],
  water_heater: ["appliancesCategory", mdiWaterBoiler],
  tv: ["appliancesCategory", mdiTelevision],
  combi_fridge: ["appliancesCategory", mdiFridge],
  fridge: ["appliancesCategory", mdiFridgeOutline],
  freezer: ["appliancesCategory", mdiFridgeTop],
  oven: ["appliancesCategory", mdiStove],
  induction_hob: ["appliancesCategory", mdiStove],
  microwave: ["appliancesCategory", mdiMicrowave],
  air_fryer: ["appliancesCategory", mdiFan],
  lighting: ["appliancesCategory", mdiLightbulb],
  network_rack: ["appliancesCategory", mdiNas],
  computer: ["appliancesCategory", mdiDesktopTowerMonitor],
  water_treatment: ["appliancesCategory", mdiWaterCheck],
  load: ["appliancesCategory", mdiFlash],
};

export function translations(locale) {
  return locale.split("-")[0] === "es" ? es : en;
}

export function interpolate(message, values) {
  return message.replace(/\{(\w+)\}/g, (_, key) => values[key]);
}

export function Icon({ type, override }) {
  return override ? <ha-icon class="mdi-icon" icon={override} aria-hidden="true" /> :
    <svg className="mdi-icon" viewBox="0 0 24 24" aria-hidden="true"><path d={TYPES[type][1]} /></svg>;
}

export function meterLabel(meter) {
  return meter.name || meter.entity_id;
}

export function powerLabel(states, entity, number, t) {
  const state = states[entity];
  if (!state?.state || !Number.isFinite(Number(state.state))) return t.unavailable;
  return `${number.format(state.state)} ${state.attributes.unit_of_measurement ?? "W"}`;
}
