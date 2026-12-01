const recordMeta = document.querySelector(".record-view:not(.record-edit) .record-meta");

if (recordMeta) {
  const desktopReport = window.matchMedia("(min-width: 861px)");
  const showReportMeta = () => {
    recordMeta.open = desktopReport.matches;
  };
  showReportMeta();
  desktopReport.addEventListener("change", showReportMeta);
}
